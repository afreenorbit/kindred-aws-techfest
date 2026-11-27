"""Spoken walkthroughs in Indian languages, on AWS: Amazon Translate turns the English text into the visitor's language
and Amazon Polly reads it aloud (MP3). Both run with the backend's own IAM role, so no key reaches the browser.

Polly has Indian voices for English and Hindi (Aditi, Kajal); for Tamil, Telugu and the others the walkthrough is
translated text, and the web app reads it with the browser's own voice. Results are cached in memory and in S3
(KINDRED_CACHE_BUCKET), so replaying a walkthrough costs nothing, and every call counts against the daily AI budget
(swapnet/budget.py). KINDRED_VOICE=off turns both off: the walkthrough is English text only."""
import hashlib
import os
import threading
from collections import OrderedDict

from swapnet import budget, config

LANGUAGES = {
    "en-IN": "English", "hi-IN": "हिन्दी", "ta-IN": "தமிழ்", "te-IN": "తెలుగు", "kn-IN": "ಕನ್ನಡ", "ml-IN": "മലയാളം",
    "bn-IN": "বাংলা", "mr-IN": "मराठी", "gu-IN": "ગુજરાતી", "pa-IN": "ਪੰਜਾਬੀ", "od-IN": "ଓଡ଼ିଆ",
}
# Amazon Translate's language codes
_TRANSLATE = {"hi-IN": "hi", "ta-IN": "ta", "te-IN": "te", "kn-IN": "kn", "ml-IN": "ml", "bn-IN": "bn", "mr-IN": "mr",
              "gu-IN": "gu", "pa-IN": "pa", "od-IN": "or"}
ENGINE = os.getenv("KINDRED_POLLY_ENGINE", "standard")   # "standard" ($4/M characters) or "neural" ($16/M)
VOICES = {"en-IN": os.getenv("KINDRED_POLLY_VOICE_EN", "Aditi" if ENGINE == "standard" else "Kajal"),
          "hi-IN": os.getenv("KINDRED_POLLY_VOICE_HI", "Aditi" if ENGINE == "standard" else "Kajal")}
BUCKET = os.getenv("KINDRED_CACHE_BUCKET", "")


class _Cache(OrderedDict):
    def __init__(self, size: int):
        super().__init__()
        self.size = size
        self.lock = threading.Lock()

    def put(self, k, v):
        with self.lock:
            self[k] = v
            self.move_to_end(k)
            while len(self) > self.size:
                self.popitem(last=False)
        return v


_translated, _audio = _Cache(2000), _Cache(400)
_clients: dict = {}


def _client(name: str):
    if name not in _clients:
        import boto3
        _clients[name] = boto3.client(name, region_name=config.AWS_REGION)
    return _clients[name]


def enabled() -> bool:
    v = os.getenv("KINDRED_VOICE", "").strip().lower()
    if v in ("off", "0", "false", "no"):
        return False
    return v in ("polly", "on", "1", "true") or bool(os.getenv("AWS_LAMBDA_FUNCTION_NAME"))


def can_speak(lang: str) -> bool:
    return enabled() and lang in VOICES


def status() -> dict:
    return {"enabled": enabled(), "provider": "amazon-polly" if enabled() else None, "languages": LANGUAGES,
            "spoken": sorted(VOICES), "budget": budget.status() if enabled() else None,
            "how": "set KINDRED_VOICE=polly (AWS credentials with Polly and Translate)" if not enabled() else None}


def _s3_key(kind: str, *parts: str) -> str:
    return f"{kind}/" + hashlib.sha256("\0".join(parts).encode()).hexdigest()


def _s3_get(key: str) -> bytes | None:
    if not BUCKET:
        return None
    try:
        return _client("s3").get_object(Bucket=BUCKET, Key=key)["Body"].read()
    except Exception:
        return None


def _s3_put(key: str, body: bytes, content_type: str) -> None:
    if not BUCKET:
        return
    try:
        _client("s3").put_object(Bucket=BUCKET, Key=key, Body=body, ContentType=content_type)
    except Exception:
        pass


def translate(text: str, lang: str) -> str:
    """English text in another language. English, voice off, or over budget: the text as it is."""
    if lang == "en-IN" or lang not in _TRANSLATE or not enabled() or not text.strip():
        return text
    k = (text, lang)
    if k in _translated:
        return _translated[k]
    key = _s3_key("translate", lang, text)
    hit = _s3_get(key)
    if hit is not None:
        return _translated.put(k, hit.decode("utf-8"))
    try:
        budget.check()
    except budget.OverBudget:
        return text
    body = text[:2000]
    out = _client("translate").translate_text(Text=body, SourceLanguageCode="en", TargetLanguageCode=_TRANSLATE[lang],
                                              Settings={"Formality": "FORMAL"} if _TRANSLATE[lang] == "hi" else {})
    budget.chars("translate", len(body))
    result = out.get("TranslatedText") or text
    _s3_put(key, result.encode("utf-8"), "text/plain; charset=utf-8")
    return _translated.put(k, result)


def speak(text: str, lang: str) -> bytes:
    """MP3 audio of the text, read in that language. ValueError for a language Polly has no voice for."""
    if lang not in LANGUAGES:
        raise ValueError(f"unsupported language {lang}")
    if lang not in VOICES:
        raise ValueError(f"Amazon Polly has no {LANGUAGES[lang]} voice; the walkthrough shows the text instead")
    k = (text, lang)
    if k in _audio:
        return _audio[k]
    key = _s3_key("voice", ENGINE, VOICES[lang], lang, text)
    hit = _s3_get(key)
    if hit is not None:
        return _audio.put(k, hit)
    budget.check()
    body = text[:2500]
    out = _client("polly").synthesize_speech(Text=body, OutputFormat="mp3", VoiceId=VOICES[lang], LanguageCode=lang,
                                             Engine=ENGINE)
    audio = out["AudioStream"].read()
    budget.chars(f"polly:{ENGINE}", len(body))
    _s3_put(key, audio, "audio/mpeg")
    return _audio.put(k, audio)
