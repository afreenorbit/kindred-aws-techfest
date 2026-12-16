"""Fill a JSON template for deploy.sh and check the result is valid JSON.

    python render.py IN OUT NAME=value ...    replaces every __NAME__ in IN with value
    python render.py IN OUT setting:key=123   sets States.Settings.Result.key = 123 (the state machine's settings)"""
import json
import sys

src, dst, *pairs = sys.argv[1:]
text = open(src, encoding="utf-8").read()
settings = {}
for p in pairs:
    k, v = p.split("=", 1)
    if k.startswith("setting:"):
        settings[k[len("setting:"):]] = int(float(v))
    else:
        text = text.replace(f"__{k}__", v)
doc = json.loads(text)
if settings:
    doc["States"]["Settings"]["Result"].update(settings)
left = [w for w in ("__FUNCTION_ARN__", "__EVENT_BUS__", "__REGION__", "__FUNCTION__", "__TABLE__", "__STATE_MACHINE_ARN__",
                    "__BUS__", "__RECORDS_BUCKET__") if w in json.dumps(doc)]
if left:
    sys.exit(f"render.py: {src} still has {', '.join(left)}")
json.dump(doc, open(dst, "w", encoding="utf-8"), indent=1)
