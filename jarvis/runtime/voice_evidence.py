"""Preuve locale des tours vocaux envoyés au cerveau (phrases fantômes, 7 décembre 2026).

Des phrases que la personne n'a jamais dites (« OK. », « Non pas. ») partaient au PA comme les siennes. Pour
qu'un prochain cas se démontre au lieu de se deviner, chaque tour **envoyé** laisse :

- une ligne `voice.turn_evidence` au journal (écrite par le bridge : texte, confiance, proximité de la lecture,
  voix locale mesurée, adressage) ;
- l'audio du segment que le fournisseur a transcrit, en WAV, ici : `<racine runtime>/voice-evidence/`.

Vie privée : le WAV ne quitte jamais ce poste (aucun envoi, aucun journal distant), vit hors du dépôt (la racine
runtime est ignorée par git), est borné aux `MAX_FILES` derniers tours et à `MAX_AGE_S`, et se coupe avec
`JARVIS_VOICE_EVIDENCE=0`. Rien n'est écrit pour un segment écarté (bruit, écho, salle) : seulement pour ce qui
est parti au cerveau comme la parole de la personne. Détail : `docs/voice-lifecycle.md` § *Phantom sentences*.
"""

from __future__ import annotations

import os
import re
import time
import wave
from collections.abc import Mapping
from pathlib import Path

#: Les cinquante derniers tours envoyés, au plus sept jours.
MAX_FILES = 50
MAX_AGE_S = 7 * 24 * 3600.0
#: Un segment plus long est tronqué à sa fin (au-delà, ce n'est plus une phrase courte suspecte).
MAX_SECONDS = 30.0
ENV_SWITCH = "JARVIS_VOICE_EVIDENCE"
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def evidence_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Allumé par défaut ; `JARVIS_VOICE_EVIDENCE=0` (ou `false`, `no`, `off`) le coupe."""

    raw = (os.environ if environ is None else environ).get(ENV_SWITCH, "1")
    return raw.strip().lower() not in {"0", "false", "no", "off"}


class VoiceEvidenceStore:
    """Écrit le WAV d'un tour envoyé, puis élague le dossier. Ne lève jamais : la preuve ne coûte jamais un tour."""

    def __init__(self, root: Path, *, sample_rate: int = 24000, max_files: int = MAX_FILES,
                 max_age_s: float = MAX_AGE_S, clock=time.time) -> None:  # noqa: ANN001
        self.root = Path(root)
        self.sample_rate = int(sample_rate)
        self.max_files = max(1, int(max_files))
        self.max_age_s = float(max_age_s)
        self._clock = clock

    def write(self, pcm: bytes, *, correlation_id: str | None) -> Path | None:
        """Le chemin du WAV écrit (PCM 16 bits mono), ou None (rien à écrire, ou échec disque)."""

        if not pcm:
            return None
        limit = int(MAX_SECONDS * self.sample_rate) * 2
        pcm = pcm[-limit:]
        if len(pcm) % 2:
            pcm = pcm[1:]
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(self._clock()))
        name = f"{stamp}-{_SAFE.sub('_', correlation_id or 'turn')[:80]}.wav"
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            path = self.root / name
            with wave.open(str(path), "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(self.sample_rate)
                handle.writeframes(pcm)
            now = self._clock()
            os.utime(path, (now, now))  # l'âge se mesure sur la même horloge que l'élagage
        except OSError:
            return None
        self.prune()
        return path

    def prune(self) -> int:
        """Retirer ce qui dépasse les bornes (âge, nombre). Rend le nombre de fichiers retirés."""

        try:
            files = sorted((p for p in self.root.glob("*.wav") if p.is_file()), key=lambda p: p.stat().st_mtime)
        except OSError:
            return 0
        now = self._clock()
        removed = 0
        keep: list[Path] = []
        for path in files:
            try:
                if now - path.stat().st_mtime > self.max_age_s:
                    path.unlink()
                    removed += 1
                    continue
            except OSError:
                continue
            keep.append(path)
        for path in keep[:-self.max_files] if len(keep) > self.max_files else []:
            try:
                path.unlink()
                removed += 1
            except OSError:
                continue
        return removed


__all__ = ["ENV_SWITCH", "MAX_AGE_S", "MAX_FILES", "VoiceEvidenceStore", "evidence_enabled"]
