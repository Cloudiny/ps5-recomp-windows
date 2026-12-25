# ps5-recomp-windows — Lightweight EN/ES UI localization for PS5RecompHub.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Detect OS locale, persist language choice ('en' | 'es'), and translate Hub UI strings."""

from __future__ import annotations

import json
import locale
import os
from pathlib import Path

from hub import config_home

SUPPORTED_LANGUAGES = ("en", "es")

_STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "eyebrow": "PLAYSTATION 5 STATIC RECOMPILATIONS",
        "headline": "Choose Your Port",
        "search_placeholder": "Search by Title ID or game (e.g. PPSA99206, Fire Emblem, Zelda)...",
        "view_grid": "Grid View",
        "view_carousel": "3D Carousel",
        "footer_ready": "Ready — pick a port to open its workspace.",
        "connect_ps5": "● Connect PS5",
        "minimize_tip": "Minimize",
        "fullscreen_tip": "Toggle Fullscreen (F11)",
        "close_tip": "Close PS5RecompHub",
        "doctor_btn": "Doctor",
        "doctor_title": "Environment Doctor",
        "doctor_intro": "Quick read-only check of RAM, free disk space, toolchain, and optional PS5 connectivity.",
        "doctor_copy": "Copy Report",
        "doctor_copied": "Copied",
        "doctor_refresh": "Re-run Checks",
        "close": "Close",
        "lang_toggle_tooltip": "Switch language (EN / ES)",
        "badge_fast_update": "Fast Update (eboot.bin)",
        "badge_full_rebuild": "Full Rebuild",
        "badge_update_avail": "Update available: {tag}",
        "whats_new_btn": "What's New",
        "report_update_hint": "A newer release ({tag}) is available for {name}. Try updating first before filing a bug report.",
        "build_ps5": "Build PS5",
        "deploy_ps5": "Deploy to PS5 (FTP)",
        "fast_update_btn": "Send eboot.bin (Fast Update)",
        "ps5_setup_btn": "PS5 Setup...",
        "uninstall_ps5_btn": "Uninstall from PS5...",
        "auto_deploy_chk": "Auto-Deploy to PS5 after Build",
        "auto_deploy_hint": "Tip: Keep Auto-Deploy checked to install directly on your PS5. Only uncheck if you want to transfer files manually.",
        "ffpkg_chk": "Pack .ffpkg (Removed)",
        "ffpkg_hint": "Output format: Loose Files only (fast eboot.bin updates). Single-file .ffpkg has been removed — the next major version will run natively on PS5, where .ffpkg will not be supported.",
        "prompts_chk": "PlayStation Prompts",
        "contract_defaults_note": "Auto-configured defaults: {summary} — Resolution, FrameGen & FPS HUD can be adjusted anytime from the in-game PS5 menu.",
        "local_backups_box": "Local Save Backups (Timestamped .zip Archive)",
        "backup_saved": "Save backup created: {name}",
        "backup_none": "No local save backups yet.",
        "backup_btn": "Backup Local Saves",
        "backup_restore_btn": "Restore Selected...",
        "backup_open_btn": "Open Backups Folder",
        "import_emu_folder_btn": "Import Emulator Save (Folder)",
        "import_save_zip_btn": "Import Save / Restore (.zip)",
        "emu_detect_label": "Detected PC Emulator Saves:",
        "emu_detect_none": "No local emulator saves detected for this game (use Import Folder / .zip below)",
        "emu_send_btn": "Send Detected Save to PS5",
        "emu_rescan_btn": "Scan PC",
        "import_emu_hint": "Auto-detects Eden, Ryujinx, Citron, Sudachi, Suyu, Torzu & Yuzu saves on your PC (or browse any decrypted folder/.zip). PS5 usernames are resolved automatically and a timestamped backup .zip is created before overwriting.",
        "save_overwrite_title": "Overwrite Existing PS5 Save?",
        "save_overwrite_body": "WARNING: Existing save data was found on PS5 for {user_label} ({count} files in {target_dir}).\n\nImporting this save will OVERWRITE your existing save for this profile (an automatic backup .zip will be created first).\n\nContinue?",
        "save_import_confirm_title": "Confirm Save Import to PS5",
        "save_import_confirm_body": "Import save into PS5 profile {user_label}?\n\nTarget folder:\n{target_dir}\n\nContinue?",
        "save_needs_first_launch_title": "Open Game Once on PS5 First",
        "save_needs_first_launch_body": "This game has not created its PS5 save slot for {user_label} yet.\n\nLaunch the game once on your PS5 under that user profile, let it reach the title screen, and then run Import again.",
        "preflight_ok": "Pre-flight OK · suggested workers: {workers}",
        "preflight_warn": "Pre-flight warning — check Doctor for details.",
        "preflight_fail": "Pre-flight failed — check Doctor before building.",
        "footer_support": "Buy Me a Coffee ↗",
        "fallback_mirror_badge": "⚠ Using Fallback Repositories ({mirror})",
        "fallback_mirror_tip": "GitHub is currently unreachable. Catalog, updates, and SHA-256 verified downloads are automatically served from the official {mirror} fallback mirror. Click to open mirror.",
        "filter_all": "All",
        "filter_official": "Official",
        "filter_community": "Community",
        "origin_official": "Official · by Cloudiny",
        "origin_community": "Community · by @{author}",
        "community_empty": "No community ports published yet — external ports can be submitted via Pull Request.",
        "community_notice_title": "Third-Party Community Port",
        "community_notice_body": "{name} ({title_id}) is a Community Port maintained by @{author} ({repo}).\n\n• It is NOT developed, maintained, or audited by Cloudiny.\n• PS5RecompHub downloads its engine .AppImage + .sha256 directly from the author's release repository.\n• Only decrypted user-owned dumps are ever supported — never enter keys or copyrighted files.\n\nDo you understand and want to open this Community Port?",
        "community_notice_accept": "I Understand — Open Port",
        "hub_whats_new_title": "PS5RecompHub — What's New in {tag}",
        "hub_whats_new_sub": "A new version of PS5RecompHub is ready ({cur} → {new}).",
        "hub_whats_new_mirror": "Serving verified update from Codeberg fallback mirror.",
        "hub_whats_new_empty": "Bug fixes, stability improvements, and Hub refinements.",
        "hub_update_now": "Update Now",
        "hub_update_open_rel": "Open Release ↗",
        "hub_update_later": "Later",
        "issue_target_label": "Report Destination:",
        "issue_target_port": "Game / Port Bug -> {repo}",
        "issue_target_hub": "PS5RecompHub App Bug -> {repo}",
        "change_engine_drive_btn": "Change Drive...",
        "change_engine_drive_tip": "Choose or move the Windows WSL2 build engine (ext4.vhdx) to another SSD/NVMe drive.",
        "hw_workers_note": "Note: Build & shader workers automatically scale down based on your PC's available RAM/CPU (and WSL2 memory on Windows) to prevent out-of-memory crashes — PCs with less RAM (e.g. 16 GB or less) use fewer workers and builds may take longer.",
    },
    "es": {
        "eyebrow": "RECOMPILACIONES ESTÁTICAS PARA PLAYSTATION 5",
        "headline": "Elige tu Port",
        "search_placeholder": "Buscar por Title ID o juego (ej. PPSA99206, Fire Emblem, Zelda)...",
        "view_grid": "Vista Cuadrícula",
        "view_carousel": "Carrusel 3D",
        "footer_ready": "Listo — elige un port para abrir su espacio de trabajo.",
        "connect_ps5": "● Conectar PS5",
        "minimize_tip": "Minimizar",
        "fullscreen_tip": "Pantalla completa (F11)",
        "close_tip": "Cerrar PS5RecompHub",
        "doctor_btn": "Doctor",
        "doctor_title": "Doctor del Entorno",
        "doctor_intro": "Revisión rápida (solo lectura) de RAM, espacio libre, herramientas y conexión opcional a la PS5.",
        "doctor_copy": "Copiar Reporte",
        "doctor_copied": "Copiado",
        "doctor_refresh": "Re-ejecutar",
        "close": "Cerrar",
        "lang_toggle_tooltip": "Cambiar idioma (EN / ES)",
        "badge_fast_update": "Fast Update (eboot.bin)",
        "badge_full_rebuild": "Full Rebuild",
        "badge_update_avail": "Actualización disponible: {tag}",
        "whats_new_btn": "Novedades",
        "report_update_hint": "Hay una versión más nueva ({tag}) para {name}. Prueba actualizar primero antes de abrir un reporte.",
        "build_ps5": "Compilar PS5",
        "deploy_ps5": "Enviar a PS5 (FTP)",
        "fast_update_btn": "Enviar eboot.bin (Fast Update)",
        "ps5_setup_btn": "Configurar PS5...",
        "uninstall_ps5_btn": "Desinstalar de PS5...",
        "auto_deploy_chk": "Auto-enviar a PS5 al terminar",
        "auto_deploy_hint": "Consejo: Déjalo marcado para instalar directo en tu PS5. Desmárcalo solo si subirás archivos manualmente.",
        "ffpkg_chk": "Empaquetar .ffpkg (Removido)",
        "ffpkg_hint": "Formato de salida: solo archivos sueltos / Loose Files (updates rápidos de eboot.bin). Se removió .ffpkg — la próxima versión mayor correrá de forma nativa en PS5 y .ffpkg no será soportado.",
        "prompts_chk": "Botones de PlayStation",
        "contract_defaults_note": "Ajustes automáticos del port: {summary} — Resolución, FrameGen y HUD de FPS se pueden cambiar en cualquier momento desde el menú in-game de PS5.",
        "local_backups_box": "Respaldos Locales de Partidas (.zip con fecha)",
        "backup_saved": "Respaldo de partida creado: {name}",
        "backup_none": "Aún no hay respaldos locales de partidas.",
        "backup_btn": "Respaldar Partidas",
        "backup_restore_btn": "Restaurar Seleccionado...",
        "backup_open_btn": "Abrir Carpeta de Respaldos",
        "import_emu_folder_btn": "Importar Save de Emulador (Carpeta)",
        "import_save_zip_btn": "Importar Save / Restaurar (.zip)",
        "emu_detect_label": "Saves de Emulador Detectados en PC:",
        "emu_detect_none": "No se detectaron saves locales de emulador para este juego (usa Importar Carpeta / .zip abajo)",
        "emu_send_btn": "Enviar Save Detectado a PS5",
        "emu_rescan_btn": "Escanear PC",
        "import_emu_hint": "Autodetecta saves locales de Eden, Ryujinx, Citron, Sudachi, Suyu, Torzu y Yuzu en tu PC (o elige cualquier carpeta/.zip desencriptado). Detecta tu usuario real de PS5 y crea un respaldo .zip automático antes de sobreescribir.",
        "save_overwrite_title": "¿Sobreescribir Partida Existente en PS5?",
        "save_overwrite_body": "ADVERTENCIA: Ya existe una partida guardada en PS5 para {user_label} ({count} archivos en {target_dir}).\n\nAl importar esta partida se SOBREESCRIBIRÁ la partida actual de este perfil (se creará un respaldo .zip automático antes de continuar).\n\n¿Deseas continuar?",
        "save_import_confirm_title": "Confirmar Importación de Partida a PS5",
        "save_import_confirm_body": "¿Importar partida en el perfil de PS5 {user_label}?\n\nCarpeta destino:\n{target_dir}\n\n¿Deseas continuar?",
        "save_needs_first_launch_title": "Abre el Juego Una Vez en PS5 Primero",
        "save_needs_first_launch_body": "Este juego aún no ha creado su carpeta de guardado en PS5 para {user_label}.\n\nAbre el juego una vez en tu PS5 con ese usuario hasta la pantalla de título y vuelve a importar.",
        "preflight_ok": "Pre-flight OK · workers sugeridos: {workers}",
        "preflight_warn": "Advertencia en pre-flight — revisa Doctor.",
        "preflight_fail": "Pre-flight falló — revisa Doctor antes de compilar.",
        "footer_support": "Buy Me a Coffee ↗",
        "fallback_mirror_badge": "⚠ Usando Repositorios Fallback ({mirror})",
        "fallback_mirror_tip": "GitHub no está accesible en este momento. El catálogo, las actualizaciones y las descargas verificadas por SHA-256 se obtienen automáticamente desde el mirror oficial de respaldo en {mirror}. Haz clic para abrir el mirror.",
        "filter_all": "Todos",
        "filter_official": "Oficiales",
        "filter_community": "Comunidad",
        "origin_official": "Oficial · por Cloudiny",
        "origin_community": "Comunidad · por @{author}",
        "community_empty": "Aún no hay ports comunitarios publicados — se pueden enviar mediante Pull Request.",
        "community_notice_title": "Port Comunitario de Terceros",
        "community_notice_body": "{name} ({title_id}) es un Port Comunitario mantenido por @{author} ({repo}).\n\n• NO es desarrollado, mantenido ni auditado por Cloudiny.\n• PS5RecompHub descarga su motor .AppImage + .sha256 directamente desde el repositorio del autor.\n• Solo se aceptan dumps propios desencriptados — nunca compartas llaves ni archivos con copyright.\n\n¿Entiendes y deseas abrir este Port Comunitario?",
        "community_notice_accept": "Entiendo — Abrir Port",
        "hub_whats_new_title": "PS5RecompHub — Novedades en {tag}",
        "hub_whats_new_sub": "Hay una nueva versión de PS5RecompHub disponible ({cur} → {new}).",
        "hub_whats_new_mirror": "Actualización verificada desde el mirror de respaldo en Codeberg.",
        "hub_whats_new_empty": "Correcciones de errores, mejoras de estabilidad y pulido del Hub.",
        "hub_update_now": "Actualizar Ahora",
        "hub_update_open_rel": "Abrir Release ↗",
        "hub_update_later": "Más Tarde",
        "issue_target_label": "Destino del Reporte:",
        "issue_target_port": "Error del Juego / Port -> {repo}",
        "issue_target_hub": "Error de la App PS5RecompHub -> {repo}",
        "change_engine_drive_btn": "Cambiar Disco...",
        "change_engine_drive_tip": "Elige o mueve el motor WSL2 de compilación (ext4.vhdx) a otro SSD/NVMe.",
        "hw_workers_note": "Nota: Los workers de compilación y shaders se ajustan automáticamente a la RAM/CPU disponible de tu PC (y a la memoria de WSL2 en Windows) para evitar cierres por falta de memoria — equipos con menos RAM (p. ej. 16 GB o menos) usan menos workers y el build puede tardar más.",
    },
}


def _settings_path() -> Path:
    return config_home() / "hub_settings.json"


def detect_system_language() -> str:
    """Return 'es' if the OS locale appears to be Spanish, else 'en'."""
    for var in ("PS5_HUB_LANG", "LC_ALL", "LC_MESSAGES", "LANG"):
        val = (os.environ.get(var) or "").strip().lower()
        if val.startswith("es"):
            return "es"
        if val.startswith("en"):
            return "en"
    try:
        loc = (locale.getlocale()[0] or "").lower()
        if loc.startswith("es"):
            return "es"
    except Exception:
        pass
    return "en"


def get_language() -> str:
    """Return active UI language ('en' or 'es'), respecting persisted user preference."""
    path = _settings_path()
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            lang = str(data.get("language", "")).strip().lower()
            if lang in SUPPORTED_LANGUAGES:
                return lang
        except Exception:
            pass
    return detect_system_language()


def set_language(lang: str) -> str:
    """Persist UI language preference ('en' or 'es') and return the saved value."""
    normalized = str(lang or "").strip().lower()
    if normalized not in SUPPORTED_LANGUAGES:
        raise ValueError(f"Unsupported language {lang!r}; expected one of {SUPPORTED_LANGUAGES}")
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, object] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    data["language"] = normalized
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return normalized


def t(key: str, *, lang: str | None = None, **kwargs: object) -> str:
    """Translate *key* in the active (or specified) language with optional format args."""
    active = lang if lang in SUPPORTED_LANGUAGES else get_language()
    template = _STRINGS.get(active, _STRINGS["en"]).get(key) or _STRINGS["en"].get(key) or key
    if kwargs:
        try:
            return template.format(**kwargs)
        except Exception:
            return template
    return template
