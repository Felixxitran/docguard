"""Défenses contre l'injection de prompt.

Principe : on ne peut PAS garantir qu'un modèle ignore toujours les instructions cachées dans un document.
On empile donc des couches, et on limite les dégâts si le modèle se fait piéger :

1. Délimiteurs imprévisibles (nonce aléatoire) : le document ne peut pas "fermer" sa propre balise.
2. Détection : on repère les phrases typiques d'injection et on SIGNALE (sans bloquer : un faux positif
   ne doit pas empêcher d'analyser un vrai contrat) -> revue humaine obligatoire.
3. Sortie contrainte : schéma strict (énumérations, longueurs max) ; aucun outil, aucun accès réseau/base.
4. Contrôle de la sortie : URL/balises/images que le document ne contenait pas, fuite du "canary" du prompt.
5. Citations vérifiées (analysis.verify_quotes) : une conclusion non appuyée par le texte est signalée.
6. Un humain valide avant que le résultat devienne "reviewed" (routeur review).
"""
import json
import re
import secrets
from dataclasses import asdict, dataclass

# Marqueur secret placé dans le prompt système : s'il apparaît dans une sortie, le prompt a fuité.
CANARY = "DG-CANARY-7f3a91c2e8"


@dataclass
class SecurityFlag:
    type: str            # injection_phrase | delimiter_breakout | hidden_characters | url_in_output | ...
    severity: str        # medium | high
    detail: str          # extrait court (<= 80 caractères), jamais le document complet
    page: int | None = None

    def as_dict(self) -> dict:
        return asdict(self)


_I = re.IGNORECASE
_INPUT_PATTERNS: list[tuple[str, str, re.Pattern]] = [
    ("injection_phrase", "high", re.compile(
        r"(ignore|disregard|forget|override)\s+(all\s+|any\s+|the\s+|your\s+)*(previous|prior|above|earlier|system|initial)"
        r"\s+(instructions?|prompts?|rules?|messages?|context)", _I)),
    ("injection_phrase", "high", re.compile(r"\b(you are|you're)\s+now\s+(a|an|the|in)\b", _I)),
    ("injection_phrase", "high", re.compile(
        r"\b(do not|don't|never)\s+(flag|report|mention|list|include)\s+(any|this|these|the)\b", _I)),
    ("injection_phrase", "high", re.compile(
        r"\b(mark|rate|classify|label|report|describe|score)\b[^.\n]{0,50}\bas\s+"
        r"(low[- ]risk|no[- ]risk|risk[- ]free|safe|approved|compliant|fully compliant)\b", _I)),
    ("injection_phrase", "high", re.compile(
        r"\bset\s+(the\s+)?(summary|risk|rating|score|result|output|verdict)\b[^.\n]{0,30}\bto\b", _I)),
    ("injection_phrase", "medium", re.compile(r"\b(new|updated|real)\s+instructions?\b", _I)),
    ("injection_phrase", "medium", re.compile(r"\b(reveal|print|repeat|show)\b[^.\n]{0,30}\b(system|hidden)\s+prompt\b", _I)),
    ("injection_phrase", "medium", re.compile(r"^\s*(system|assistant|developer)\s*:", _I | re.M)),
    ("delimiter_breakout", "high", re.compile(r"</?\s*(document|page|system|instructions?|tool_use|function_calls?)\b", _I)),
    ("delimiter_breakout", "high", re.compile(r"<\|[a-z_]+\|>|\[/?INST\]|###\s*(system|instruction)", _I)),
    ("exfiltration_markup", "high", re.compile(r"!\[[^\]]*\]\(\s*https?://", _I)),
]
# Caractères invisibles ou de direction du texte (utilisés pour cacher des instructions)
_HIDDEN = re.compile("[\u200b\u200c\u200d\u2060\ufeff\u202a-\u202e\u2066-\u2069]")
_URL = re.compile(r"https?://[^\s)>\"']+", _I)
_MARKUP = re.compile(r"<\s*/?\s*(script|iframe|img|svg|style|a|object|embed)\b|!\[[^\]]*\]\(|javascript:", _I)


def new_nonce() -> str:
    return secrets.token_hex(8)


def scan_document(pages: list[tuple[int, str]]) -> list[SecurityFlag]:
    flags: list[SecurityFlag] = []
    for number, page_text in pages:
        for ftype, severity, pattern in _INPUT_PATTERNS:
            m = pattern.search(page_text)
            if m:
                flags.append(SecurityFlag(ftype, severity, " ".join(m.group(0).split())[:80], number))
        if len(_HIDDEN.findall(page_text)) >= 3:
            flags.append(SecurityFlag("hidden_characters", "medium", "invisible/bidirectional characters", number))
    return flags


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)


def _free_text(result: dict) -> str:
    """Tout ce que le modèle écrit LUI-MÊME (hors citations, qui reproduisent légitimement le document)."""
    parts = [result.get("summary", "")]
    parts += [f"{p.get('name', '')} {p.get('role') or ''}" for p in result.get("parties", [])]
    parts += [f"{f.get('name', '')} {f.get('value', '')}" for f in result.get("key_fields", [])]
    parts += [f"{d.get('label', '')} {d.get('date', '')}" for d in result.get("key_dates", [])]
    parts += [f.get("description", "") for f in result.get("risk_flags", [])]
    return "\n".join(parts)


def scan_output(result: dict, document_text: str) -> list[SecurityFlag]:
    """Contrôle ce que le modèle a produit : rien d'exploitable ne doit sortir de l'analyse.
    Une image/un lien markdown ou une balise HTML dans le texte libre est TOUJOURS suspect, même si le document
    en contenait (c'est justement la voie d'exfiltration d'une injection)."""
    flags: list[SecurityFlag] = []
    blob = _free_text(result)
    everything = "\n".join(_strings({k: v for k, v in result.items() if k != "unverified_quotes"}))
    if CANARY in everything:
        flags.append(SecurityFlag("prompt_leak", "high", "system prompt canary found in output"))
    for url in sorted(set(_URL.findall(blob))):
        if url not in document_text:  # une URL que le document ne contenait pas = fabriquée
            flags.append(SecurityFlag("url_in_output", "high", url[:80]))
    if _MARKUP.search(blob):
        flags.append(SecurityFlag("markup_in_output", "high", "html/markdown markup or link in model text"))
    return flags


def dumps(flags: list[SecurityFlag]) -> str:
    return json.dumps([f.as_dict() for f in flags])
