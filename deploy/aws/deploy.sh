#!/usr/bin/env bash
# Deploy KindRed to AWS with the AWS CLI (idempotent: run it again to update). Everything is pay-per-use, sized to cost
# a few dollars a month at most (deploy/aws/README.md has the bill):
#
#   Amazon DynamoDB        the graphs and small expiring keys (one on-demand table, TTL on `exp`)
#   AWS Lambda             the API (a container image), with a function URL and a cap of 25 concurrent instances
#   Amazon ECR             the API's image (only the last 2 kept)
#   Amazon S3              the static web app; a cache for spoken and translated walkthroughs (expires in 30 days); and
#                          the swap records bucket: every repair decision and locked swap as JSON under Object Lock
#   Amazon CloudFront      HTTPS in front of both; /api/* goes to Lambda, the rest to S3; a CloudFront Function routes pages
#   Amazon EventBridge     Scheduler: the agents' watch, once a minute (skipped while nobody is using the site). And the
#                          `kindred` event bus: agents announce swap events; rules start the repair workflow (LabTestFailed)
#                          and write a locked swap's record (SwapLocked); an archive keeps every event 90 days
#   AWS Step Functions     `kindred-swap-repair`: a broken swap waits for a person (callback), escalates if nobody
#                          decides, then writes its record to S3 and announces it
#   Amazon Bedrock         Ask KindRed's model (Groq until the account has Bedrock access); Amazon Polly and
#                          Amazon Translate: spoken walkthroughs
#   AWS IAM                one role each for the function, the scheduler, the workflow and the event rules
#   Amazon CloudWatch      the function's logs, kept 3 days, and the `kindred` dashboard (Lambda, DynamoDB write
#                          conflicts, workflows, events, records)
#   AWS Systems Manager    Parameter Store: the secret CloudFront sends to the function, and the Groq key
#   AWS Budgets            a monthly budget with an alert (set ALERT_EMAIL to be emailed at 80% and 100%)
#
# Usage (from the repo root, with Docker running):
#   bash deploy/aws/deploy.sh [all|base|api|flow|dashboard|web|budget|seed|config]
set -euo pipefail
export MSYS_NO_PATHCONV=1 AWS_PAGER=""

REGION="${AWS_REGION:-ap-south-1}"
APP="${APP:-kindred}"
BUDGET_USD="${BUDGET_USD:-5}"
AI_DAILY_USD="${AI_DAILY_USD:-0.10}"
RECORDS_DAYS="${RECORDS_DAYS:-365}"             # how long a swap record can't be changed or deleted (Object Lock)
REPAIR_WAIT_HOURS="${REPAIR_WAIT_HOURS:-24}"    # how long the repair workflow waits for a person before escalating
REPAIR_ESCALATED_DAYS="${REPAIR_ESCALATED_DAYS:-7}"
STEP="${1:-all}"

ACCOUNT=$(command aws sts get-caller-identity --query Account --output text | tr -d '\r\n')
TABLE="$APP"
FUNCTION="$APP-api"
REPO="$APP-api"
WEB_BUCKET="$APP-web-$ACCOUNT-$REGION"
CACHE_BUCKET="$APP-cache-$ACCOUNT-$REGION"
RECORDS_BUCKET="$APP-records-$ACCOUNT-$REGION"
BUS="$APP"
STATE_MACHINE="$APP-swap-repair"
SM_ARN="arn:aws:states:$REGION:$ACCOUNT:stateMachine:$STATE_MACHINE"
ROLE="$APP-api-role"
SCHED_ROLE="$APP-scheduler-role"
FLOW_ROLE="$APP-workflow-role"
EVENTS_ROLE="$APP-events-role"
REGISTRY="$ACCOUNT.dkr.ecr.$REGION.amazonaws.com"
IMAGE="$REGISTRY/$REPO"
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
# aws.exe and docker on Windows need Windows paths (cygpath), and aws.exe ends its lines with CRs there.
w() { cygpath -m "$1" 2>/dev/null || echo "$1"; }
aws() { command aws --region "$REGION" "$@" | tr -d '\r'; }
say() { printf '\n== %s\n' "$*"; }

# ------------------------------------------------------------------ data: DynamoDB, S3, SSM
data() {
  say "DynamoDB table $TABLE (on-demand)"
  if ! aws dynamodb describe-table --table-name "$TABLE" >/dev/null 2>&1; then
    aws dynamodb create-table --table-name "$TABLE" --billing-mode PAY_PER_REQUEST \
      --attribute-definitions AttributeName=pk,AttributeType=S AttributeName=sk,AttributeType=S \
      --key-schema AttributeName=pk,KeyType=HASH AttributeName=sk,KeyType=RANGE \
      --tags Key=app,Value="$APP" >/dev/null
    aws dynamodb wait table-exists --table-name "$TABLE"
  fi
  aws dynamodb update-time-to-live --table-name "$TABLE" \
    --time-to-live-specification Enabled=true,AttributeName=exp >/dev/null 2>&1 || true

  for b in "$WEB_BUCKET" "$CACHE_BUCKET"; do
    say "S3 bucket $b (private)"
    if ! aws s3api head-bucket --bucket "$b" >/dev/null 2>&1; then
      aws s3api create-bucket --bucket "$b" --create-bucket-configuration LocationConstraint="$REGION" >/dev/null
    fi
    aws s3api put-public-access-block --bucket "$b" --public-access-block-configuration \
      BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
    aws s3api put-bucket-tagging --bucket "$b" --tagging "TagSet=[{Key=app,Value=$APP}]"
  done
  cat > "$TMP/lifecycle.json" <<EOF
{"Rules": [{"ID": "expire-cache", "Status": "Enabled", "Filter": {"Prefix": ""}, "Expiration": {"Days": 30},
            "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1}}]}
EOF
  aws s3api put-bucket-lifecycle-configuration --bucket "$CACHE_BUCKET" --lifecycle-configuration "file://$(w "$TMP/lifecycle.json")"

  # Swap records: one JSON file per decision, kept under Object Lock (governance mode) so it can't be overwritten or
  # deleted for RECORDS_DAYS. Object Lock has to be switched on when the bucket is made, and it turns versioning on.
  say "S3 bucket $RECORDS_BUCKET (swap records, Object Lock for $RECORDS_DAYS days)"
  if ! aws s3api head-bucket --bucket "$RECORDS_BUCKET" >/dev/null 2>&1; then
    aws s3api create-bucket --bucket "$RECORDS_BUCKET" --create-bucket-configuration LocationConstraint="$REGION" \
      --object-lock-enabled-for-bucket >/dev/null
  fi
  aws s3api put-public-access-block --bucket "$RECORDS_BUCKET" --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
  aws s3api put-bucket-tagging --bucket "$RECORDS_BUCKET" --tagging "TagSet=[{Key=app,Value=$APP}]"
  cat > "$TMP/lock.json" <<EOF
{"ObjectLockEnabled": "Enabled", "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": $RECORDS_DAYS}}}
EOF
  aws s3api put-object-lock-configuration --bucket "$RECORDS_BUCKET" --object-lock-configuration "file://$(w "$TMP/lock.json")"

  say "Origin secret in SSM Parameter Store"
  if ! SECRET=$(aws ssm get-parameter --name "/$APP/origin-secret" --with-decryption --query Parameter.Value --output text 2>/dev/null); then
    SECRET=$(openssl rand -hex 24)
    aws ssm put-parameter --name "/$APP/origin-secret" --type SecureString --value "$SECRET" >/dev/null
  fi
  export SECRET
}

# ------------------------------------------------------------------ IAM
iam() {
  say "IAM role $ROLE"
  cat > "$TMP/trust-lambda.json" <<'EOF'
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
EOF
  if ! aws iam get-role --role-name "$ROLE" >/dev/null 2>&1; then
    aws iam create-role --role-name "$ROLE" --assume-role-policy-document "file://$(w "$TMP/trust-lambda.json")" \
      --tags Key=app,Value="$APP" >/dev/null
  fi
  cat > "$TMP/policy.json" <<EOF
{"Version": "2012-10-17", "Statement": [
  {"Sid": "Logs", "Effect": "Allow", "Action": ["logs:CreateLogStream", "logs:PutLogEvents"],
   "Resource": "arn:aws:logs:$REGION:$ACCOUNT:log-group:/aws/lambda/$FUNCTION:*"},
  {"Sid": "Graphs", "Effect": "Allow",
   "Action": ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:Query",
              "dynamodb:BatchWriteItem", "dynamodb:DescribeTable"],
   "Resource": "arn:aws:dynamodb:$REGION:$ACCOUNT:table/$TABLE"},
  {"Sid": "Cache", "Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject"], "Resource": "arn:aws:s3:::$CACHE_BUCKET/*"},
  {"Sid": "Voice", "Effect": "Allow", "Action": ["polly:SynthesizeSpeech", "translate:TranslateText"], "Resource": "*"},
  {"Sid": "Model", "Effect": "Allow", "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
   "Resource": ["arn:aws:bedrock:$REGION::foundation-model/openai.gpt-oss-120b-1:0",
                "arn:aws:bedrock:$REGION::foundation-model/openai.gpt-oss-20b-1:0"]},
  {"Sid": "Self", "Effect": "Allow", "Action": "lambda:InvokeFunction",
   "Resource": "arn:aws:lambda:$REGION:$ACCOUNT:function:$FUNCTION"},
  {"Sid": "Events", "Effect": "Allow", "Action": "events:PutEvents", "Resource": "arn:aws:events:$REGION:$ACCOUNT:event-bus/$BUS"},
  {"Sid": "WorkflowCallbacks", "Effect": "Allow",
   "Action": ["states:SendTaskSuccess", "states:SendTaskFailure", "states:SendTaskHeartbeat"], "Resource": "*"},
  {"Sid": "Records", "Effect": "Allow", "Action": ["s3:PutObject", "s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectRetention"],
   "Resource": "arn:aws:s3:::$RECORDS_BUCKET/*"},
  {"Sid": "RecordsList", "Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::$RECORDS_BUCKET"}
]}
EOF
  aws iam put-role-policy --role-name "$ROLE" --policy-name "$APP-api" --policy-document "file://$(w "$TMP/policy.json")"

  say "IAM role $SCHED_ROLE"
  cat > "$TMP/trust-sched.json" <<EOF
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "scheduler.amazonaws.com"},
  "Action": "sts:AssumeRole", "Condition": {"StringEquals": {"aws:SourceAccount": "$ACCOUNT"}}}]}
EOF
  if ! aws iam get-role --role-name "$SCHED_ROLE" >/dev/null 2>&1; then
    aws iam create-role --role-name "$SCHED_ROLE" --assume-role-policy-document "file://$(w "$TMP/trust-sched.json")" \
      --tags Key=app,Value="$APP" >/dev/null
  fi
  cat > "$TMP/sched-policy.json" <<EOF
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "lambda:InvokeFunction",
  "Resource": "arn:aws:lambda:$REGION:$ACCOUNT:function:$FUNCTION"}]}
EOF
  aws iam put-role-policy --role-name "$SCHED_ROLE" --policy-name "$APP-scheduler" --policy-document "file://$(w "$TMP/sched-policy.json")"

  say "IAM role $FLOW_ROLE (Step Functions: call the function, announce on the bus)"
  cat > "$TMP/trust-flow.json" <<EOF
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "states.amazonaws.com"},
  "Action": "sts:AssumeRole", "Condition": {"StringEquals": {"aws:SourceAccount": "$ACCOUNT"}}}]}
EOF
  if ! aws iam get-role --role-name "$FLOW_ROLE" >/dev/null 2>&1; then
    aws iam create-role --role-name "$FLOW_ROLE" --assume-role-policy-document "file://$(w "$TMP/trust-flow.json")" \
      --tags Key=app,Value="$APP" >/dev/null
  fi
  cat > "$TMP/flow-policy.json" <<EOF
{"Version": "2012-10-17", "Statement": [
  {"Effect": "Allow", "Action": "lambda:InvokeFunction",
   "Resource": ["arn:aws:lambda:$REGION:$ACCOUNT:function:$FUNCTION", "arn:aws:lambda:$REGION:$ACCOUNT:function:$FUNCTION:*"]},
  {"Effect": "Allow", "Action": "events:PutEvents", "Resource": "arn:aws:events:$REGION:$ACCOUNT:event-bus/$BUS"}]}
EOF
  aws iam put-role-policy --role-name "$FLOW_ROLE" --policy-name "$APP-workflow" --policy-document "file://$(w "$TMP/flow-policy.json")"

  say "IAM role $EVENTS_ROLE (EventBridge: start the repair workflow)"
  cat > "$TMP/trust-events.json" <<EOF
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "events.amazonaws.com"},
  "Action": "sts:AssumeRole", "Condition": {"StringEquals": {"aws:SourceAccount": "$ACCOUNT"}}}]}
EOF
  if ! aws iam get-role --role-name "$EVENTS_ROLE" >/dev/null 2>&1; then
    aws iam create-role --role-name "$EVENTS_ROLE" --assume-role-policy-document "file://$(w "$TMP/trust-events.json")" \
      --tags Key=app,Value="$APP" >/dev/null
  fi
  cat > "$TMP/events-policy.json" <<EOF
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "states:StartExecution", "Resource": "$SM_ARN"}]}
EOF
  aws iam put-role-policy --role-name "$EVENTS_ROLE" --policy-name "$APP-events" --policy-document "file://$(w "$TMP/events-policy.json")"
}

# ------------------------------------------------------------------ the function's settings
# Ask KindRed's model: Groq's free tier by default (gpt-oss-120b, falling back to gpt-oss-20b), costing nothing. Set
# ASK_PROVIDER=bedrock once this account has Bedrock model access. The Groq key lives in SSM Parameter Store as a
# SecureString at /$APP/groq-api-key (put it there yourself; see deploy/aws/README.md) and is never in the repo.
ASK_PROVIDER="${ASK_PROVIDER:-groq}"
envjson() {
  GROQ_KEY=$(aws ssm get-parameter --name "/$APP/groq-api-key" --with-decryption --query Parameter.Value --output text 2>/dev/null || true)
  [ -n "$GROQ_KEY" ] || { [ "$ASK_PROVIDER" = "groq" ] && echo "   (no /$APP/groq-api-key in SSM yet: Ask KindRed answers with its rules until it is added)"; }
  ENVJSON=$(cat <<EOF
{"Variables": {"KINDRED_STORE": "dynamodb", "KINDRED_TABLE": "$TABLE", "KINDRED_ASK_PROVIDER": "$ASK_PROVIDER",
  "KINDRED_GROQ_MODEL": "openai/gpt-oss-120b", "KINDRED_GROQ_FALLBACK": "openai/gpt-oss-20b", "GROQ_API_KEY": "$GROQ_KEY",
  "KINDRED_BEDROCK_MODEL": "openai.gpt-oss-120b-1:0", "KINDRED_BEDROCK_FALLBACK": "openai.gpt-oss-20b-1:0",
  "KINDRED_VOICE": "polly", "KINDRED_POLLY_ENGINE": "standard", "KINDRED_CACHE_BUCKET": "$CACHE_BUCKET",
  "KINDRED_AI_DAILY_USD": "$AI_DAILY_USD", "KINDRED_ORIGIN_SECRET": "$SECRET", "KINDRED_WATCH": "0", "HOME": "/tmp",
  "KINDRED_EVENT_BUS": "$BUS", "KINDRED_RECORDS_BUCKET": "$RECORDS_BUCKET", "KINDRED_RECORDS_DAYS": "$RECORDS_DAYS"}}
EOF
)
}

# Only the settings (no image rebuild): e.g. after adding or changing the Groq key.
config() {
  say "Lambda settings for $FUNCTION (Ask KindRed: $ASK_PROVIDER, voice: Polly)"
  envjson
  aws lambda update-function-configuration --function-name "$FUNCTION" --environment "$ENVJSON" >/dev/null
  aws lambda wait function-updated-v2 --function-name "$FUNCTION"
}

# ------------------------------------------------------------------ API: ECR image, Lambda, function URL, schedule
api() {
  say "ECR repository $REPO"
  if ! aws ecr describe-repositories --repository-names "$REPO" >/dev/null 2>&1; then
    aws ecr create-repository --repository-name "$REPO" --image-scanning-configuration scanOnPush=false \
      --tags Key=app,Value="$APP" >/dev/null
  fi
  cat > "$TMP/ecr-lifecycle.json" <<'EOF'
{"rules": [{"rulePriority": 1, "description": "keep the last 2 images", "selection": {"tagStatus": "any",
  "countType": "imageCountMoreThan", "countNumber": 2}, "action": {"type": "expire"}}]}
EOF
  aws ecr put-lifecycle-policy --repository-name "$REPO" --lifecycle-policy-text "file://$(w "$TMP/ecr-lifecycle.json")" >/dev/null

  say "Build and push the API image"
  TAG="$(date +%Y%m%d%H%M%S)"
  aws ecr get-login-password | docker login --username AWS --password-stdin "$REGISTRY" >/dev/null
  docker build --platform linux/amd64 --provenance=false -f "$(w "$HERE/Dockerfile.lambda")" -t "$IMAGE:$TAG" "$(w "$ROOT")"
  docker push "$IMAGE:$TAG" >/dev/null
  DIGEST=$(aws ecr describe-images --repository-name "$REPO" --image-ids imageTag="$TAG" --query 'imageDetails[0].imageDigest' --output text)

  say "CloudWatch log group (3 days)"
  aws logs create-log-group --log-group-name "/aws/lambda/$FUNCTION" >/dev/null 2>&1 || true
  aws logs put-retention-policy --log-group-name "/aws/lambda/$FUNCTION" --retention-in-days 3

  envjson
  ROLE_ARN=$(aws iam get-role --role-name "$ROLE" --query Role.Arn --output text)
  say "Lambda function $FUNCTION"
  if ! aws lambda get-function --function-name "$FUNCTION" >/dev/null 2>&1; then
    for i in 1 2 3 4 5 6; do   # a new role takes a few seconds before Lambda may assume it
      if aws lambda create-function --function-name "$FUNCTION" --package-type Image --code ImageUri="$IMAGE@$DIGEST" \
          --role "$ROLE_ARN" --architectures x86_64 --memory-size 1536 --timeout 120 --ephemeral-storage Size=512 \
          --environment "$ENVJSON" --tags app="$APP" >/dev/null 2>"$TMP/err"; then break; fi
      grep -q "cannot be assumed" "$TMP/err" || { cat "$TMP/err"; exit 1; }
      sleep 10
    done
    aws lambda wait function-active-v2 --function-name "$FUNCTION"
  else
    aws lambda update-function-code --function-name "$FUNCTION" --image-uri "$IMAGE@$DIGEST" >/dev/null
    aws lambda wait function-updated-v2 --function-name "$FUNCTION"
    aws lambda update-function-configuration --function-name "$FUNCTION" --memory-size 1536 --timeout 120 \
      --environment "$ENVJSON" >/dev/null
    aws lambda wait function-updated-v2 --function-name "$FUNCTION"
  fi
  # A ceiling on how many copies can run at once: a flood of requests is turned away, not billed. The pool page opens
  # ~15 requests at once (one per hospital), so 10 turned some of a single visitor's page away; 25 leaves room.
  aws lambda put-function-concurrency --function-name "$FUNCTION" --reserved-concurrent-executions "${CONCURRENCY:-25}" >/dev/null
  aws lambda put-function-event-invoke-config --function-name "$FUNCTION" --maximum-retry-attempts 0 \
    --maximum-event-age-in-seconds 300 >/dev/null

  say "Function URL"
  if ! aws lambda get-function-url-config --function-name "$FUNCTION" >/dev/null 2>&1; then
    aws lambda create-function-url-config --function-name "$FUNCTION" --auth-type NONE >/dev/null
  fi
  aws lambda add-permission --function-name "$FUNCTION" --statement-id public-url --action lambda:InvokeFunctionUrl \
    --principal "*" --function-url-auth-type NONE >/dev/null 2>&1 || true
  aws lambda add-permission --function-name "$FUNCTION" --statement-id public-url-invoke --action lambda:InvokeFunction \
    --principal "*" --invoked-via-function-url >/dev/null 2>&1 || true

  say "EventBridge Scheduler: the agents' watch, every minute"
  FN_ARN=$(aws lambda get-function --function-name "$FUNCTION" --query Configuration.FunctionArn --output text)
  SCHED_ARN=$(aws iam get-role --role-name "$SCHED_ROLE" --query Role.Arn --output text)
  TARGET=$(printf '{"Arn": "%s", "RoleArn": "%s", "Input": "{\\"kindred_task\\": \\"sweep\\"}", "RetryPolicy": {"MaximumRetryAttempts": 0}}' "$FN_ARN" "$SCHED_ARN")
  if aws scheduler get-schedule --name "$APP-watch" >/dev/null 2>&1; then
    aws scheduler update-schedule --name "$APP-watch" --schedule-expression "rate(1 minute)" \
      --flexible-time-window Mode=OFF --target "$TARGET" >/dev/null
  else
    for i in 1 2 3 4 5 6; do
      if aws scheduler create-schedule --name "$APP-watch" --schedule-expression "rate(1 minute)" \
          --flexible-time-window Mode=OFF --target "$TARGET" >/dev/null 2>"$TMP/err"; then break; fi
      cat "$TMP/err"; sleep 10
    done
  fi
}

# ------------------------------------------------------------------ flow: EventBridge bus, rules, archive; Step Functions
flow() {
  FN_ARN=$(aws lambda get-function --function-name "$FUNCTION" --query Configuration.FunctionArn --output text)

  say "EventBridge event bus $BUS"
  if ! aws events describe-event-bus --name "$BUS" >/dev/null 2>&1; then
    aws events create-event-bus --name "$BUS" --tags Key=app,Value="$APP" >/dev/null
  fi
  BUS_ARN=$(aws events describe-event-bus --name "$BUS" --query Arn --output text)

  say "EventBridge archive $APP-events (every event, 90 days, replayable)"
  if ! aws events describe-archive --archive-name "$APP-events" >/dev/null 2>&1; then
    aws events create-archive --archive-name "$APP-events" --event-source-arn "$BUS_ARN" --retention-days 90 \
      --event-pattern '{"source": [{"prefix": "kindred."}]}' >/dev/null
  fi

  say "Step Functions state machine $STATE_MACHINE"
  python "$(w "$HERE/render.py")" "$(w "$HERE/swap-repair.asl.json")" "$(w "$TMP/asl.json")" \
    FUNCTION_ARN="$FN_ARN" EVENT_BUS="$BUS" \
    "setting:wait_seconds=$((REPAIR_WAIT_HOURS * 3600))" "setting:wait_hours=$REPAIR_WAIT_HOURS" \
    "setting:escalated_wait_seconds=$((REPAIR_ESCALATED_DAYS * 86400))"
  FLOW_ROLE_ARN=$(aws iam get-role --role-name "$FLOW_ROLE" --query Role.Arn --output text)
  if aws stepfunctions describe-state-machine --state-machine-arn "$SM_ARN" >/dev/null 2>&1; then
    aws stepfunctions update-state-machine --state-machine-arn "$SM_ARN" --definition "file://$(w "$TMP/asl.json")" \
      --role-arn "$FLOW_ROLE_ARN" >/dev/null
  else
    for i in 1 2 3 4 5 6; do   # a new role takes a few seconds before Step Functions may assume it
      if aws stepfunctions create-state-machine --name "$STATE_MACHINE" --type STANDARD --definition "file://$(w "$TMP/asl.json")" \
          --role-arn "$FLOW_ROLE_ARN" --tags key=app,value="$APP" >/dev/null 2>"$TMP/err"; then break; fi
      cat "$TMP/err"; sleep 10
    done
  fi

  say "EventBridge rule: LabTestFailed starts the repair workflow"
  EVENTS_ROLE_ARN=$(aws iam get-role --role-name "$EVENTS_ROLE" --query Role.Arn --output text)
  aws events put-rule --name "$APP-lab-test-failed" --event-bus-name "$BUS" --state ENABLED \
    --description "A lab test broke a swap: start the KindRed repair workflow" \
    --event-pattern '{"source": ["kindred.exchange"], "detail-type": ["LabTestFailed"]}' >/dev/null
  cat > "$TMP/targets-repair.json" <<EOF
[{"Id": "repair-workflow", "Arn": "$SM_ARN", "RoleArn": "$EVENTS_ROLE_ARN", "InputPath": "\$.detail",
  "RetryPolicy": {"MaximumRetryAttempts": 20, "MaximumEventAgeInSeconds": 3600}}]
EOF
  aws events put-targets --rule "$APP-lab-test-failed" --event-bus-name "$BUS" --targets "file://$(w "$TMP/targets-repair.json")" >/dev/null

  say "EventBridge rule: SwapLocked writes the swap's record to S3"
  RULE_ARN=$(aws events put-rule --name "$APP-swap-locked" --event-bus-name "$BUS" --state ENABLED \
    --description "A swap is locked for surgery: write its record to the S3 records bucket" \
    --event-pattern '{"source": ["kindred.exchange"], "detail-type": ["SwapLocked"]}' --query RuleArn --output text)
  cat > "$TMP/targets-locked.json" <<EOF
[{"Id": "swap-record", "Arn": "$FN_ARN", "RetryPolicy": {"MaximumRetryAttempts": 20, "MaximumEventAgeInSeconds": 3600}}]
EOF
  aws events put-targets --rule "$APP-swap-locked" --event-bus-name "$BUS" --targets "file://$(w "$TMP/targets-locked.json")" >/dev/null
  aws lambda add-permission --function-name "$FUNCTION" --statement-id "$APP-swap-locked" --action lambda:InvokeFunction \
    --principal events.amazonaws.com --source-arn "$RULE_ARN" >/dev/null 2>&1 || true
}

# ------------------------------------------------------------------ CloudWatch dashboard
dashboard() {
  say "CloudWatch dashboard $APP"
  python "$(w "$HERE/render.py")" "$(w "$HERE/dashboard.json")" "$(w "$TMP/dashboard.json")" \
    REGION="$REGION" FUNCTION="$FUNCTION" TABLE="$TABLE" STATE_MACHINE_ARN="$SM_ARN" BUS="$BUS" RECORDS_BUCKET="$RECORDS_BUCKET"
  aws cloudwatch put-dashboard --dashboard-name "$APP" --dashboard-body "file://$(w "$TMP/dashboard.json")" >/dev/null
  say "Dashboard: https://$REGION.console.aws.amazon.com/cloudwatch/home?region=$REGION#dashboards/dashboard/$APP"
}

# ------------------------------------------------------------------ web: static export to S3, CloudFront in front
web() {
  FN_URL=$(aws lambda get-function-url-config --function-name "$FUNCTION" --query FunctionUrl --output text)
  FN_HOST=$(echo "$FN_URL" | sed -E 's#https://([^/]+)/?#\1#')

  say "Build the web app (static export)"
  docker run --rm -v "$(w "$ROOT/web")":/web -v "$APP-web-modules":/web/node_modules -e NEXT_PUBLIC_API_URL= \
    -e NEXT_TELEMETRY_DISABLED=1 -w /web node:22-alpine sh -c "npm install --no-audit --no-fund --loglevel=error && npx next build" >/dev/null

  say "Upload to s3://$WEB_BUCKET"
  aws s3 sync "$(w "$ROOT/web/out/_next")" "s3://$WEB_BUCKET/_next" --delete --cache-control "public,max-age=31536000,immutable" >/dev/null
  aws s3 sync "$(w "$ROOT/web/out")" "s3://$WEB_BUCKET" --delete --exclude "_next/*" --cache-control "public,max-age=0,must-revalidate" >/dev/null

  say "CloudFront Function (page routing)"
  CFN="$APP-router"
  if aws cloudfront describe-function --name "$CFN" >/dev/null 2>&1; then
    ETAG=$(aws cloudfront describe-function --name "$CFN" --query ETag --output text)
    ETAG=$(aws cloudfront update-function --name "$CFN" --if-match "$ETAG" --function-config Comment="KindRed page routing",Runtime=cloudfront-js-2.0 \
      --function-code "fileb://$(w "$HERE/cloudfront-router.js")" --query ETag --output text)
  else
    ETAG=$(aws cloudfront create-function --name "$CFN" --function-config Comment="KindRed page routing",Runtime=cloudfront-js-2.0 \
      --function-code "fileb://$(w "$HERE/cloudfront-router.js")" --query ETag --output text)
  fi
  aws cloudfront publish-function --name "$CFN" --if-match "$ETAG" >/dev/null
  CFN_ARN=$(aws cloudfront describe-function --name "$CFN" --stage LIVE --query FunctionSummary.FunctionMetadata.FunctionARN --output text)

  say "CloudFront origin access control for S3"
  OAC=$(aws cloudfront list-origin-access-controls --query "OriginAccessControlList.Items[?Name=='$APP-web'].Id | [0]" --output text)
  if [ "$OAC" = "None" ] || [ -z "$OAC" ]; then
    OAC=$(aws cloudfront create-origin-access-control --origin-access-control-config \
      "Name=$APP-web,SigningProtocol=sigv4,SigningBehavior=always,OriginAccessControlOriginType=s3" --query OriginAccessControl.Id --output text)
  fi

  DIST=$(aws cloudfront list-distributions --query "DistributionList.Items[?Comment=='$APP'].Id | [0]" --output text)
  cat > "$TMP/dist.json" <<EOF
{
  "CallerReference": "$APP-$(date +%s)",
  "Comment": "$APP",
  "Aliases": {"Quantity": 0},
  "Enabled": true,
  "PriceClass": "PriceClass_200",
  "HttpVersion": "http2and3",
  "IsIPV6Enabled": true,
  "DefaultRootObject": "index.html",
  "Origins": {"Quantity": 2, "Items": [
    {"Id": "web", "DomainName": "$WEB_BUCKET.s3.$REGION.amazonaws.com", "OriginAccessControlId": "$OAC",
     "S3OriginConfig": {"OriginAccessIdentity": ""}},
    {"Id": "api", "DomainName": "$FN_HOST",
     "CustomHeaders": {"Quantity": 1, "Items": [{"HeaderName": "X-Origin-Verify", "HeaderValue": "$SECRET"}]},
     "CustomOriginConfig": {"HTTPPort": 80, "HTTPSPort": 443, "OriginProtocolPolicy": "https-only",
       "OriginSslProtocols": {"Quantity": 1, "Items": ["TLSv1.2"]}, "OriginReadTimeout": 60, "OriginKeepaliveTimeout": 5}}
  ]},
  "DefaultCacheBehavior": {
    "TargetOriginId": "web", "ViewerProtocolPolicy": "redirect-to-https", "Compress": true,
    "CachePolicyId": "658327ea-f89d-4fab-a63d-7e88639e58f6",
    "ResponseHeadersPolicyId": "67f7725c-6f97-4210-82d7-5512b31e9d03",
    "AllowedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"], "CachedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]}},
    "FunctionAssociations": {"Quantity": 1, "Items": [{"EventType": "viewer-request", "FunctionARN": "$CFN_ARN"}]}
  },
  "CacheBehaviors": {"Quantity": 1, "Items": [{
    "PathPattern": "/api/*", "TargetOriginId": "api", "ViewerProtocolPolicy": "redirect-to-https", "Compress": true,
    "CachePolicyId": "4135ea2d-6df8-44a3-9df3-4b5a84be39ad",
    "OriginRequestPolicyId": "b689b0a8-53d0-40ab-baf2-68738e2966ac",
    "AllowedMethods": {"Quantity": 7, "Items": ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"],
                       "CachedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]}}
  }]}
}
EOF
  if [ "$DIST" = "None" ] || [ -z "$DIST" ]; then
    say "Create CloudFront distribution"
    DIST=$(aws cloudfront create-distribution --distribution-config "file://$(w "$TMP/dist.json")" --query Distribution.Id --output text)
  else
    say "Update CloudFront distribution $DIST"
    # An update must send the whole config, so start from the live one and lay our settings over it.
    aws cloudfront get-distribution-config --id "$DIST" > "$TMP/current.json"
    ETAG=$(python -c "import json,sys; print(json.load(open(sys.argv[1]))['ETag'])" "$(w "$TMP/current.json")")
    python "$(w "$HERE/merge_cf.py")" "$(w "$TMP/current.json")" "$(w "$TMP/dist.json")" "$(w "$TMP/merged.json")"
    aws cloudfront update-distribution --id "$DIST" --if-match "$ETAG" --distribution-config "file://$(w "$TMP/merged.json")" >/dev/null
    aws cloudfront create-invalidation --distribution-id "$DIST" --paths "/*" >/dev/null
  fi
  DIST_ARN="arn:aws:cloudfront::$ACCOUNT:distribution/$DIST"
  cat > "$TMP/bucket-policy.json" <<EOF
{"Version": "2012-10-17", "Statement": [{"Sid": "CloudFrontReadsTheSite", "Effect": "Allow",
  "Principal": {"Service": "cloudfront.amazonaws.com"}, "Action": "s3:GetObject", "Resource": "arn:aws:s3:::$WEB_BUCKET/*",
  "Condition": {"StringEquals": {"AWS:SourceArn": "$DIST_ARN"}}}]}
EOF
  aws s3api put-bucket-policy --bucket "$WEB_BUCKET" --policy "file://$(w "$TMP/bucket-policy.json")"
  DOMAIN=$(aws cloudfront get-distribution --id "$DIST" --query Distribution.DomainName --output text)
  aws ssm put-parameter --name "/$APP/site" --type String --value "https://$DOMAIN" --overwrite >/dev/null
  say "Site: https://$DOMAIN"
}

# ------------------------------------------------------------------ budget
budget() {
  say "AWS Budgets: $APP-monthly (\$$BUDGET_USD a month)"
  cat > "$TMP/budget.json" <<EOF
{"BudgetName": "$APP-monthly", "BudgetLimit": {"Amount": "$BUDGET_USD", "Unit": "USD"}, "TimeUnit": "MONTHLY",
 "BudgetType": "COST"}
EOF
  if ! command aws budgets describe-budget --account-id "$ACCOUNT" --budget-name "$APP-monthly" >/dev/null 2>&1; then
    command aws budgets create-budget --account-id "$ACCOUNT" --budget "file://$(w "$TMP/budget.json")" >/dev/null
  else
    command aws budgets update-budget --account-id "$ACCOUNT" --new-budget "file://$(w "$TMP/budget.json")" >/dev/null
  fi
  if [ -n "${ALERT_EMAIL:-}" ]; then
    for pct in 80 100; do
      command aws budgets create-notification --account-id "$ACCOUNT" --budget-name "$APP-monthly" \
        --notification "NotificationType=ACTUAL,ComparisonOperator=GREATER_THAN,Threshold=$pct,ThresholdType=PERCENTAGE" \
        --subscribers "SubscriptionType=EMAIL,Address=$ALERT_EMAIL" >/dev/null 2>&1 || true
    done
    command aws budgets create-notification --account-id "$ACCOUNT" --budget-name "$APP-monthly" \
      --notification "NotificationType=FORECASTED,ComparisonOperator=GREATER_THAN,Threshold=100,ThresholdType=PERCENTAGE" \
      --subscribers "SubscriptionType=EMAIL,Address=$ALERT_EMAIL" >/dev/null 2>&1 || true
  fi
}

seed() {
  SITE=$(aws ssm get-parameter --name "/$APP/site" --query Parameter.Value --output text)
  say "Load the demo into DynamoDB ($SITE/api/demo/reset)"
  curl -sS -X POST "$SITE/api/demo/reset" --max-time 120 | head -c 400; echo
}

case "$STEP" in
  all) data; iam; api; flow; web; dashboard; budget; seed ;;
  api) data; iam; api; flow ;;
  flow) data; iam; flow ;;
  dashboard) dashboard ;;
  web) data; web ;;
  budget) budget ;;
  base) data; iam ;;
  seed) seed ;;
  config) data; config ;;
  *) echo "usage: $0 [all|base|api|flow|dashboard|web|budget|seed|config]"; exit 2 ;;
esac
