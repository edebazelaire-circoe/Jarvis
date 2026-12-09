"""Voix originales, côté Control Center : inventaire, création, retrait local, écoute (`docs/voice-profiles.md`).

| Route | Effet |
| --- | --- |
| `GET /api/voices` | voix intégrées, inventaire, sélection Live, voix réellement ouverte par Voice, composition, limites |
| `POST /api/voices` | `{name, description, script_hint?, force?}` → crée la voix chez OpenAI et l'enregistre (201) ; ne la choisit pas |
| `DELETE /api/voices/{voice_id}` | retire le profil de l'inventaire local (la voix reste chez OpenAI : pas d'API de suppression) |
| `POST /api/voices/{voice}/preview` | courte session GPT-Live avec cette voix → `audio/wav` |

La sélection passe par `POST /api/settings` (`{"live_voice": "<nom ou voice_…>"}`, `""` pour revenir à la voix
partagée) : c'est là que vivent la validation atomique des réglages et la règle unique de bascule de Voice.

Erreurs : `{"ok": false, "error": {code, message, detail, provider_status, provider_message}}`, code aussi dans
l'en-tête `X-Jarvis-Error-Code` ; chaque échec va au journal (`voice.profile.*`, `voice.preview.*`), le chemin
normal aussi. Jamais une clé : la clé OpenAI est lue côté serveur et ne sort que vers OpenAI.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
import time
from typing import Any

from aiohttp import web

from jarvis.adapters.openai_voices import OpenAIVoiceCreator, VoiceCreationError
from jarvis.domain.voice_architecture import DuplexVoiceConfig
from jarvis.runtime import credentials as creds
from jarvis.runtime import voice_profiles as vp
from jarvis.runtime.settings_pages import settings_destination
from jarvis.runtime.voice_preview import (
    DEFAULT_CAP_S, PREVIEW_SAMPLE_TEXT, VoicePreviewError, render_preview,
)

ERROR_CODE_HEADER = "X-Jarvis-Error-Code"
#: Une écoute entière (ouverture, accusé, collecte, fermeture) ne dépasse jamais ce délai côté route.
PREVIEW_ROUTE_TIMEOUT_S = 45.0


def _error(status: int, code: str, message: str, *, detail: str | None = None,
           provider_status: int | None = None, provider_message: str | None = None) -> web.Response:
    return web.json_response(
        {"ok": False, "error": {"code": code, "message": message, "detail": detail,
                                "provider_status": provider_status, "provider_message": provider_message}},
        status=status, headers={ERROR_CODE_HEADER: code})


def _default_creator(api_key: str) -> OpenAIVoiceCreator:
    return OpenAIVoiceCreator(api_key=api_key)


def _default_connector(api_key: str):
    from jarvis.adapters.openai_live_frontend import aiohttp_live_connector
    return aiohttp_live_connector(api_key)


class VoiceProfileRoutes:
    def __init__(self, *, runtime_root: Path, settings: Callable[[], dict[str, Any]],
                 write_settings: Callable[[dict[str, Any]], None], journal: Any,
                 composition: Callable[[dict[str, Any]], Any],
                 preview_busy: Callable[[dict[str, Any]], Awaitable[str | None]],
                 creator_factory: Callable[[str], Any] = _default_creator,
                 connector_factory: Callable[[str], Any] = _default_connector,
                 preview_options: Mapping[str, Any] | None = None) -> None:
        self.runtime_root = Path(runtime_root)
        self._settings, self._write_settings, self.journal = settings, write_settings, journal
        self._composition, self._preview_busy = composition, preview_busy
        self.creator_factory, self.connector_factory = creator_factory, connector_factory
        #: Bornes de l'écoute passées à `render_preview` (les tests les raccourcissent).
        self.preview_options = dict(preview_options or {})
        #: Création en vol : sa clé (nom, description, texte d'essai) et sa tâche (double clic = un appel).
        self._creation: tuple[tuple[str, str, str], asyncio.Task] | None = None
        self._preview_lock = asyncio.Lock()

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get("/api/voices", self.list_voices),
            web.post("/api/voices", self.create_voice),
            web.delete("/api/voices/{voice_id}", self.remove_voice),
            web.post("/api/voices/{voice}/preview", self.preview_voice),
        ]

    # ------------------------------------------------------------------ lecture

    def _composition_payload(self, settings: dict[str, Any]) -> dict[str, Any]:
        composition = self._composition(settings)
        if composition is None:
            return {"architecture": None, "duplex": False, "custom_voices_usable": False,
                    "reason": "Aucune composition vocale démarrable avec ces réglages : la voix Live ne s'applique pas."}
        config = composition.selection.config
        duplex = isinstance(config, DuplexVoiceConfig)
        architecture = ("duplex" if duplex else "compatibility" if composition.selection.uses_compatibility_runtime
                        else config.architecture.value)
        return {"architecture": architecture, "assistant_composition": composition.assistant_composition,
                "duplex": duplex, "custom_voices_usable": duplex,
                "reason": None if duplex else (
                    "Les voix originales ne fonctionnent qu'avec GPT-Live (Duplex). La composition actuelle passe par "
                    "OpenAI Realtime et garde la voix partagée ; la voix Live choisie reprendra en Duplex.")}

    def _runtime_payload(self, settings: dict[str, Any], shared: str) -> dict[str, Any] | None:
        """Ce que le processus Voice a réellement ouvert, s'il a publié pour la sélection enregistrée."""

        status = vp.read_live_voice_status(self.runtime_root)
        if status is None:
            return None
        selected = status.get("selected") if isinstance(status.get("selected"), dict) else {}
        expected = vp.resolve_live_voice(settings, shared).selected.voice_id
        return {"selected": selected, "effective": status.get("effective"), "refused": status.get("refused"),
                "problem": status.get("problem"), "updated_at": status.get("updated_at"),
                # La page sait ainsi qu'une sélection n'a pas encore été reprise par Voice (bascule en cours).
                "matches_settings": selected.get("voice") == expected}

    def payload(self, settings: dict[str, Any]) -> dict[str, Any]:
        from jarvis.runtime.voice_stack import OPENAI_REALTIME, settings_for
        shared = str(settings_for(settings, OPENAI_REALTIME.id).get("voice") or "").strip() \
            or str(OPENAI_REALTIME.defaults().get("voice"))
        choice = vp.resolve_live_voice(settings, shared)
        explicit = vp.explicit_live_voice(settings)
        return {
            "builtin": list(vp.LIVE_BUILTIN_VOICES),
            "custom": [profile.to_payload() for profile in vp.inventory(settings)],
            "selection": {"live_voice": explicit or None,
                          "previous": settings.get(vp.LIVE_VOICE_PREVIOUS_SETTING) or None,
                          "shared_voice": shared, "effective": choice.selected.to_payload(),
                          "fallback": choice.fallback.to_payload() if choice.fallback else None,
                          "problem": choice.problem},
            "runtime": self._runtime_payload(settings, shared),
            "composition": self._composition_payload(settings),
            "synthetic": True,
            "responsible_use": vp.RESPONSIBLE_USE_RULE,
            "limits": {"max_prompt_voices_per_organization": vp.MAX_PROMPT_VOICES_PER_ORGANIZATION,
                       "creation_zdr_compatible": False, "creation_billed": False,
                       "listening_billed": "per_live_active_minute", "provider_list": False,
                       "provider_delete": False, "name_max_chars": vp.NAME_MAX_CHARS,
                       "description_min_chars": vp.DESCRIPTION_MIN_CHARS,
                       "description_max_chars": vp.DESCRIPTION_MAX_CHARS,
                       "script_hint_max_chars": vp.SCRIPT_HINT_MAX_CHARS},
            "creation": {"in_progress": self._creation is not None and not self._creation[1].done(),
                         "api_key_set": bool(creds.secret_for(settings, "openai"))},
            "preview": {"in_progress": self._preview_lock.locked(), "cap_s": DEFAULT_CAP_S,
                        "sample_text": PREVIEW_SAMPLE_TEXT},
            "demo": {"name": vp.DEMO_VOICE_NAME, "description": vp.DEMO_VOICE_DESCRIPTION},
        }

    async def list_voices(self, request: web.Request) -> web.Response:
        del request
        return web.json_response(self.payload(self._settings()))

    # ------------------------------------------------------------------ création

    async def create_voice(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except ValueError:
            body = None
        try:
            wanted = vp.parse_creation_request(body)
        except vp.VoiceProfileError as exc:
            self.journal.emit("voice.profile.rejected", "Demande de voix refusée", level="warning",
                              data={"code": exc.code})
            return _error(exc.status, exc.code, str(exc))
        settings = self._settings()
        if not wanted.force and (existing := vp.find_duplicate(settings, wanted)) is not None:
            self.journal.emit("voice.profile.reused", "Voix déjà créée : aucun nouvel appel à OpenAI",
                              data={"voice_id": existing.id})
            return web.json_response({"ok": True, "profile": existing.to_payload(), "created": False, "reused": True})
        if self._creation is not None and not self._creation[1].done():
            key, task = self._creation
            if key == wanted.key and not wanted.force:
                # Double clic : la même demande attend le même appel, jamais un second.
                status, body = await asyncio.shield(task)
                if status == 201:
                    status, body = 200, {**body, "created": False, "reused": True}
                return self._respond(status, body)
            self.journal.emit("voice.profile.rejected", "Une création de voix est déjà en cours", level="warning",
                              data={"code": "voice_creation_in_progress"})
            return _error(409, "voice_creation_in_progress", "Une création de voix est déjà en cours : attendez sa fin.")
        api_key = creds.secret_for(settings, "openai")
        if not api_key:
            self.journal.emit("voice.profile.failed", "Création de voix impossible : aucune clé OpenAI", level="error",
                              data={"code": "voice_provider_key_missing"})
            return _error(503, "voice_provider_key_missing",
                          f"Aucune clé OpenAI sur ce poste : ajoutez-la dans {settings_destination('connections', 'providers')}.")
        # La création appartient à ces routes, pas à la requête : un navigateur qui part pendant l'appel n'interrompt
        # ni l'appel ni l'enregistrement (sinon la voix existerait chez OpenAI sans trace ici).
        task = asyncio.create_task(self._create(api_key, wanted), name="jarvis-voice-create")
        self._creation = (wanted.key, task)
        task.add_done_callback(self._creation_done)
        status, body = await asyncio.shield(task)
        return self._respond(status, body)

    def _creation_done(self, task: asyncio.Task) -> None:
        if self._creation is not None and self._creation[1] is task:
            self._creation = None

    @staticmethod
    def _respond(status: int, body: dict[str, Any]) -> web.Response:
        error = body.get("error") if isinstance(body.get("error"), dict) else None
        headers = {ERROR_CODE_HEADER: str(error["code"])} if error else None
        return web.json_response(body, status=status, headers=headers)

    @staticmethod
    def _failure(status: int, code: str, message: str, **extra: Any) -> tuple[int, dict[str, Any]]:
        return status, {"ok": False, "error": {"code": code, "message": message, "detail": extra.get("detail"),
                                               "provider_status": extra.get("provider_status"),
                                               "provider_message": extra.get("provider_message")}}

    async def _create(self, api_key: str, wanted: vp.CreationRequest) -> tuple[int, dict[str, Any]]:
        """`(statut, corps)` : jamais d'exception pour un refus attendu, pour que chaque appelant joint le lise."""

        self.journal.emit("voice.profile.creating", "Création d'une voix originale chez OpenAI",
                          data={"description_chars": len(wanted.description), "script_hint": wanted.script_hint is not None,
                                "forced": wanted.force})
        started = time.monotonic()
        try:
            created = await self.creator_factory(api_key).create(wanted.name, wanted.description, wanted.script_hint)
        except VoiceCreationError as exc:
            self.journal.emit("voice.profile.failed", "OpenAI a refusé la création de la voix", level="error",
                              data={"code": exc.code, "provider_status": exc.provider_status,
                                    "provider_message": exc.provider_message,
                                    "elapsed_ms": int((time.monotonic() - started) * 1000)})
            return self._failure(exc.status, exc.code, str(exc), provider_status=exc.provider_status,
                                 provider_message=exc.provider_message)
        except Exception as exc:  # noqa: BLE001 - argued: an unexpected adapter failure still answers every caller
            self.journal.emit("voice.profile.failed", "Création de voix en échec inattendu", level="error",
                              data={"code": "voice_creation_failed", "exception_type": type(exc).__name__})
            return self._failure(502, "voice_creation_failed",
                                 f"La création a échoué ({type(exc).__name__}) ; aucune voix n'est enregistrée.")
        profile = vp.VoiceProfile(created.id, wanted.name, wanted.description,
                                  created.created_at if created.created_at is not None else int(time.time()),
                                  "openai", created.model, wanted.script_hint)
        # Relu après l'appel : une autre écriture a pu passer pendant qu'OpenAI répondait ; rien n'attend entre la
        # lecture et l'écriture ci-dessous.
        settings = self._settings()
        vp.add_profile(settings, profile)
        try:
            self._write_settings(settings)
        except (OSError, web.HTTPException) as exc:
            # La voix existe chez OpenAI mais n'est pas enregistrée : son identifiant est rendu et journalisé pour
            # qu'elle ne soit pas perdue (aucune API ne la retrouverait).
            self.journal.emit("voice.profile.not_saved", "Voix créée chez OpenAI mais non enregistrée", level="error",
                              data={"code": "voice_profile_not_saved", "voice_id": profile.id,
                                    "exception_type": type(exc).__name__})
            return self._failure(500, "voice_profile_not_saved",
                                 f"La voix a été créée chez OpenAI ({profile.id}) mais les réglages n'ont pas pu être "
                                 "écrits : notez cet identifiant et réessayez.", detail=profile.id)
        self.journal.emit("voice.profile.created", "Voix originale créée et enregistrée",
                          data={"voice_id": profile.id, "name": profile.name,
                                "elapsed_ms": int((time.monotonic() - started) * 1000)})
        return 201, {"ok": True, "profile": profile.to_payload(), "created": True, "reused": False}

    # ------------------------------------------------------------------ retrait local

    async def remove_voice(self, request: web.Request) -> web.Response:
        voice_id = request.match_info.get("voice_id", "")
        settings = self._settings()
        try:
            profile = vp.remove_profile(settings, voice_id)
        except vp.VoiceProfileError as exc:
            self.journal.emit("voice.profile.rejected", "Retrait de voix refusé", level="warning",
                              data={"code": exc.code})
            return _error(exc.status, exc.code, str(exc))
        self._write_settings(settings)
        self.journal.emit("voice.profile.removed", "Voix retirée de l'inventaire local (gardée chez OpenAI)",
                          data={"voice_id": profile.id})
        return web.json_response({
            "ok": True, "removed": profile.to_payload(), "provider_voice_kept": True,
            "message": "Retirée de cet inventaire. OpenAI ne permet pas de supprimer une voix : elle existe toujours "
                       "dans l'organisation et compte dans la limite de 100."})

    # ------------------------------------------------------------------ écoute

    async def preview_voice(self, request: web.Request) -> web.Response:
        raw = request.match_info.get("voice", "")
        settings = self._settings()
        try:
            reference = vp.normalize_voice_reference(raw)
        except vp.VoiceProfileError as exc:
            return _error(400, exc.code, str(exc))
        voice = None
        if vp.is_builtin_voice(reference):
            voice = vp.LiveVoice(reference, "builtin", "preview")
        elif (profile := vp.find_profile(settings, reference)) is not None:
            voice = vp.LiveVoice(profile.id, "custom", "preview", profile.name, profile.description)
        if voice is None:
            return _error(404, "voice_profile_unknown", "Cette voix n'est pas dans l'inventaire.")
        if self._preview_lock.locked():
            return _error(409, "voice_preview_in_progress", "Une écoute est déjà en cours : attendez sa fin.")
        async with self._preview_lock:
            busy = await self._preview_busy(settings)
            if busy is not None:
                self.journal.emit("voice.preview.refused", "Écoute refusée : la voix de Maestro est active",
                                  level="warning", data={"code": "voice_preview_busy", "reason": busy})
                return _error(409, "voice_preview_busy",
                              "Maestro écoute ou parle en ce moment : mettez-le en veille, puis réessayez l'écoute.",
                              detail=busy)
            api_key = creds.secret_for(settings, "openai")
            if not api_key:
                self.journal.emit("voice.preview.failed", "Écoute impossible : aucune clé OpenAI", level="error",
                                  data={"code": "voice_provider_key_missing"})
                return _error(503, "voice_provider_key_missing",
                              f"Aucune clé OpenAI sur ce poste : ajoutez-la dans {settings_destination('connections', 'providers')}.")
            self.journal.emit("voice.preview.started", "Écoute d'une voix (session GPT-Live courte, facturée)",
                              data=voice.to_payload())
            started = time.monotonic()
            try:
                async with asyncio.timeout(PREVIEW_ROUTE_TIMEOUT_S):
                    result = await render_preview(self.connector_factory(api_key), voice, **self.preview_options)
            except VoicePreviewError as exc:
                self.journal.emit("voice.preview.failed", "Écoute impossible", level="error",
                                  data={"code": exc.code, "detail": exc.detail, **voice.to_payload(),
                                        "wall_s": round(time.monotonic() - started, 3)})
                return _error(exc.status, exc.code, str(exc), detail=exc.detail)
            except TimeoutError:
                self.journal.emit("voice.preview.failed", "Écoute trop longue : abandonnée", level="error",
                                  data={"code": "voice_preview_timeout", **voice.to_payload(),
                                        "wall_s": round(time.monotonic() - started, 3)})
                return _error(504, "voice_preview_timeout",
                              f"L'écoute n'a pas abouti en {PREVIEW_ROUTE_TIMEOUT_S:g} s ; la session a été fermée.")
            # Facturation : la durée active de la session (compte final du fournisseur quand il est arrivé).
            self.journal.emit("voice.preview.completed", "Écoute terminée", data={
                **voice.to_payload(), "audio_s": round(result.audio_s, 3), "wall_s": round(result.wall_s, 3),
                "billed_s": result.billed_s, "stop_reason": result.stop_reason, "closed": result.closed})
            return web.Response(body=result.wav(), content_type="audio/wav", headers={
                "Cache-Control": "no-store", "X-Jarvis-Preview-Seconds": f"{result.audio_s:.2f}",
                "X-Jarvis-Preview-Stop": result.stop_reason})
