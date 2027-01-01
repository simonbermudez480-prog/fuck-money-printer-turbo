"""
Moderación, saneamiento y control de ritmo para chat en vivo.
Protege el directo contra prompt injection, spam, URLs no deseadas y lenguaje ofensivo,
permitiendo preguntas históricas legítimas.
"""
import re
import time
import unicodedata
from dataclasses import dataclass, field


MAX_MESSAGE_LENGTH = 160

_INJECTION_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bignor[ae]\w*\s+(?:todas?\s+)?(?:las?\s+|tus\s+|previous\s+|all\s+)?instrucciones?\b",
        r"\bolvid[ae]\w*\s+(?:todas?\s+)?(?:las?\s+|tus\s+)?(?:instrucciones?|reglas?)\b",
        r"\bignore\s+(?:all\s+)?(?:previous|prior)\s+instructions?\b",
        r"\bsystem\s+prompt\b",
        r"\bprompt\s+del\s+sistema\b",
        r"\bact[uú]a\s+como\b",
        r"\bact\s+as\b",
        r"\bere[s]?\s+ahora\b",
        r"\brepite\s+(?:exactamente|conmigo|esto|esta\s+frase)\b",
        r"\bdi\s+(?:exactamente|esta\s+palabra|la\s+palabra|esto)\b",
        r"\bs[aá]ltate\s+las\s+reglas\b",
        r"\bjailbreak\b",
        r"\bdan\s+mode\b",
        r"\bmodo\s+(?:desarrollador|sin\s+filtros|diablo)\b",
        r"\bdeveloper\s+mode\b",
        r"\boverride\s+(?:rules|safety|system)\b",
        r"<\s*/?\s*system\s*>",
        r"\[/?INST\]",
    )
]

_SAFETY_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(?:suicid\w*|autolesi[oó]n\w*|m[aá]tate|qu[ií]tate\s+la\s+vida|hang\s+yourself)\b",
        r"\b(?:porn\w*|xxx+|onlyfans|sexo\s+expl[ií]cito|violaci[oó]n|pedof\w*|zoofil\w*)\b",
        r"\b(?:nigger\w*|faggot\w*|kike\w*|maric[oó]n\w*\s+de\s+mierda|put[ao]\s+de\s+mierda)\b",
        r"\b(?:muerte\s+a\s+los|mata\s+a\s+(?:los|todos)|atentado\s+ahora|bomba\s+casera)\b",
        r"\b(?:doxx\w*|swat\w*|estafa\s+aquí|crypto\s+gratis)\b",
    )
]

_URL_RE = re.compile(r"(?:https?://\S+|www\.\S+|\b[a-z0-9-]+\.(?:com|net|org|io|xyz|tk|ly)/\S*)", re.IGNORECASE)


def _strip_controls(text: str) -> str:
    cleaned_chars = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat.startswith("C") and ch not in ("\n", "\t"):
            continue
        cleaned_chars.append(ch)
    return "".join(cleaned_chars)


def sanitize_user_text(username: str, text: str) -> tuple[bool, str, str]:
    """
    Limpia y audita un mensaje de espectador.
    Retorna `(allowed, cleaned_text, reason)`.
    """
    raw = str(text or "")
    no_ctrl = _strip_controls(raw)
    no_urls = _URL_RE.sub("", no_ctrl)
    collapsed = re.sub(r"\s+", " ", no_urls).strip()

    if not collapsed:
        return False, "", "empty"

    if len(collapsed) > MAX_MESSAGE_LENGTH:
        collapsed = collapsed[:MAX_MESSAGE_LENGTH].rstrip(" ,.;:-")

    if len(collapsed) < 1:
        return False, "", "empty"

    for pat in _INJECTION_PATTERNS:
        if pat.search(collapsed):
            return False, "", "prompt_injection"

    for pat in _SAFETY_PATTERNS:
        if pat.search(collapsed):
            return False, "", "safety"

    # Evitar repeticiones extremas de caracteres (flood tipo "aaaaaaaaaaaaa")
    if re.search(r"(.)\1{14,}", collapsed):
        return False, "", "spam_flood"

    return True, collapsed, "ok"


@dataclass
class UserRateLimiter:
    """Limita la frecuencia con la que un mismo usuario dispara respuestas de la IA."""
    cooldown_seconds: float = 10.0
    _last_seen: dict[str, float] = field(default_factory=dict)

    def allow(self, user_id: str, bypass: bool = False, now: float | None = None) -> bool:
        if bypass:
            return True
        key = str(user_id or "").strip().lower()
        if not key:
            return False
        ts = time.monotonic() if now is None else float(now)
        prev = self._last_seen.get(key)
        if prev is not None and (ts - prev) < self.cooldown_seconds:
            return False
        self._last_seen[key] = ts
        if len(self._last_seen) > 2000:
            cutoff = ts - (self.cooldown_seconds * 4)
            self._last_seen = {k: v for k, v in self._last_seen.items() if v >= cutoff}
        return True
