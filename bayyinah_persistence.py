"""حفظ/استرجاع كامل لحالة بينة في مجلد محلي مخفي (.bayyinah_persistence/)."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import pickle
import shutil
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import streamlit as st

_APP_ROOT = Path(__file__).resolve().parent
# العارضة (ardah): المسارات القديمة في جذر المشروع بلا فقدان بيانات.
# الطائف وغيره: workspace_{dept_id}/.bayyinah_persistence/
_LEGACY_STORE_DIR = _APP_ROOT / ".bayyinah_persistence"
_active_dept_id: str = "ardah"
_STORE_DIR = _LEGACY_STORE_DIR
_STORE_FILE = _STORE_DIR / "active_workspace.pkl"
_META_FILE = _STORE_DIR / "meta.json"


def get_active_dept_id() -> str:
    return str(_active_dept_id or "ardah")


def tenant_root(dept_id: str | None = None) -> Path:
    """جذر ملفات القسم: ardah = جذر المشروع (قديم)، غيره = workspace_{id}/."""
    dept = str(dept_id or _active_dept_id or "ardah").strip() or "ardah"
    if dept == "ardah":
        return _APP_ROOT
    root = _APP_ROOT / f"workspace_{dept}"
    root.mkdir(parents=True, exist_ok=True)
    return root


def persistence_dir(dept_id: str | None = None) -> Path:
    dept = str(dept_id or _active_dept_id or "ardah").strip() or "ardah"
    if dept == "ardah":
        return _LEGACY_STORE_DIR
    return tenant_root(dept) / ".bayyinah_persistence"


def set_active_dept(dept_id: str) -> Path:
    """يضبط مجلد الخزنة للقسم النشط قبل أي حفظ/استرجاع."""
    global _active_dept_id, _STORE_DIR, _STORE_FILE, _META_FILE
    dept = str(dept_id or "ardah").strip() or "ardah"
    _active_dept_id = dept
    _STORE_DIR = persistence_dir(dept)
    _STORE_FILE = _STORE_DIR / "active_workspace.pkl"
    _META_FILE = _STORE_DIR / "meta.json"
    _ensure_dir()
    return _STORE_DIR

# مفاتيح الوسائط المعتمدة — تُحفظ وتُسترجع صراحة ولا تُمسَح عند التنقل/الحفظ
MEDIA_KEYS = (
    "sketch_data_url",
    "aerial_sketch_data_url",
    "aerial_data_url",
    "satellite_img_b64",
    "_saved_asphalt_state",
    "saved_asphalt_state",
    "_saved_satellite_state",
    "saved_satellite_state",
    "gallery_photos",
    "accident_photos_data",
    "include_sketch",
    "include_aerial",
    "aerial_place",
    "report_media_mode",
    "studio_layout_mode",
    "_studio_layout_mode",
    "_last_sketch_commit_ts",
    "_last_aerial_commit_ts",
)

# ظل التبويب 3 + مفاتيحه — لا تُحذف أبداً إلا عند حادث جديد
FORM_SHADOW_KEY = "_PERMANENT_FORM_DATA_"
TAB3_LOCKED_TEXT_KEYS = (
    "saved_accident_results_text",
    "accident_results_is_manual",
    "accident_results_rev",
    "saved_technical_description_text",
    "technical_description_is_manual",
    "technical_description_rev",
    "saved_p1_reasons_text",
    "p1_reasons_is_manual",
    "p1_reasons_rev",
    "saved_p2_reasons_text",
    "p2_reasons_is_manual",
    "p2_reasons_rev",
)
TAB3_KEYS = (
    FORM_SHADOW_KEY,
    "selected_articles",
    "accident_results",
    "technical_description",
    "legal_opinion",
    "liability_ratio_select",
    "custom_p1_ratio",
    "p1_ratio",
    "p2_ratio",
    "p1_title_input",
    "p2_role_select",
    "p2_custom_title",
    "p2_title",
    "p1_reasons",
    "p2_reasons",
    *TAB3_LOCKED_TEXT_KEYS,
    "liability_html",
    "saved_opinion_text",
    "acc_nature_sel",
    "acc_nature_custom",
    "accident_nature",
    "rights_sel",
    "rights_custom",
    "rights_status",
    "selected_actions_multi",
    "actions_taken_editor",
    "final_actions_html",
    "saved_procedures_text",
    "procedures_is_manual",
    "procedures_rev",
    "proc_ta_ver",
    "prev_selected_procs",
    "extra_procedure",
    "has_video",
    "video_clip_count",
    "video_clips",
    "video_source",
    "video_clarity",
    "video_timestamp",
    "video_findings",
    "video_custom_notes",
    "video_injected_text",
    "auto_analyze_video",
    "saved_has_animals",
    "saved_animals_desc",
    "saved_has_prop",
    "saved_prop_desc",
    "results_data_fingerprint",
    "criminal_participating_agency",
    "criminal_escaped_vehicles",
    "criminal_shots_fired",
    "criminal_contraband_found",
    "law_selection_sig",
    "tab3_content_fingerprint",
    "_actions_plural_deaths_sig",
)

_EPHEMERAL_PREFIXES = (
    "FormSubmitter:",
    "$$STREAMLIT",
    "_stcore",
    "_BAYYINAH_",
    "_top_cmd_",
    "_sidebar_save",
    "_bw_",
    "_bfu_",
    "_bclear_",
    "_bde_",
    "hijri_date_",
    "p1_acc_time_",
    "law_remove_",
    "del_photo_",
    "restore_auto_",
    "clear_text_",
    "regen_full_narrative_",
    "clip_file_",
    "mobile_gallery_uploader",
)
_EPHEMERAL_KEYS = frozenset({
    "confirm_clear",
    "_save_success_banner",
    "_sidebar_save_ok",
    "_persist_restored_ok",
    "_last_persisted_stamp",
    "_p1_save_requested",
})
_BUTTONISH = ("btn", "save", "new", "print", "del", "add", "insert", "remove")
# مفاتيح file_uploader / camera_input — لا تُحفظ ولا تُسترجع (تسبب StreamlitValueAssignmentNotAllowedError)
_FILE_CAMERA_WIDGET_EXACT = frozenset({
    "mobile_gallery_uploader",
    "video_bulk_files",
})
_FILE_CAMERA_WIDGET_PREFIXES = (
    "mobile_gallery_uploader_",
    "clip_file_",
    "camera_input_",
)
# مفاتيح محمية: لا تُحذف عند التنقل أو الحفظ أو عدم عرض الودجت
_PROTECTED_KEYS = frozenset(MEDIA_KEYS) | frozenset(TAB3_KEYS) | {FORM_SHADOW_KEY}

# بيانات فقط — لا تُسترجع مفاتيح button/download/form_submit/file_uploader/camera/data_editor/form
_DATA_WHITELIST_EXTRA = (
    "saved_acc_number",
    "saved_acc_location",
    "saved_acc_cause",
    "parties",
    "vehicles",
    "active_tab",
    "hijri_date",
    "hijri_manual_date",
    "p1_acc_date",
    "p1_acc_time",
    "p1_acc_number",
    "p1_acc_location",
    "p1_acc_cause",
    "p1_acc_type",
    "p1_acc_weather",
    "p1_acc_injuries",
    "p1_acc_deaths",
    "p1_acc_day",
    "p1_acc_month",
    "p1_acc_year",
    "p1_parties_records",
    "p1_vehicles_records",
    "p1_parties_count",
    "p1_dept_region",
    "p1_dept_branch",
    "acc_loc_value",
    "uploaded_ids",
    "processed_file_keys",
    "officer_1_name",
    "officer_1_rank",
    "officer_2_name",
    "officer_2_rank",
    "manager_name",
    "manager_rank",
    "last_saved_time",
    "last_saved_at",
    "sig_base64",
    "sketch_road_name",
    "_p1_vault",
    "page1_data",
    "_persisted_companion_vehicles",
    "_persisted_vehicle_ownership",
)
_WIDGET_ACCIDENT_KEYS = frozenset({
    "p1_acc_number",
    "p1_acc_location",
    "p1_acc_cause",
})
_RESULTS_EXTRA_WIDGET_KEYS = frozenset({
    "results_animal_loss_enabled",
    "results_animal_loss_text",
    "results_property_damage_enabled",
    "results_property_damage_text",
})
_RESULTS_EXTRA_SAVED_KEYS = frozenset({
    "saved_has_animals",
    "saved_animals_desc",
    "saved_has_prop",
    "saved_prop_desc",
})
_SAVED_ACC_KEY_MAP = {
    "p1_acc_number": "saved_acc_number",
    "p1_acc_location": "saved_acc_location",
    "p1_acc_cause": "saved_acc_cause",
}


def _ensure_dir() -> None:
    _STORE_DIR.mkdir(parents=True, exist_ok=True)


def _is_file_or_camera_widget_key(key: str) -> bool:
    """مفاتيح ودجات الرفع/الكاميرا — ممنوعة من الحفظ والاسترجاع والتعيين في session_state."""
    if not isinstance(key, str) or not key:
        return False
    if key in _FILE_CAMERA_WIDGET_EXACT:
        return True
    if any(key.startswith(prefix) for prefix in _FILE_CAMERA_WIDGET_PREFIXES):
        return True
    if key.endswith("_camera") or key.endswith("_uploader"):
        return True
    if "camera_input" in key:
        return True
    return False


def _is_ui_widget_key(key: str) -> bool:
    """تجاهل مفاتيح button/download/form_submit/file_uploader/camera/data_editor/form."""
    if not isinstance(key, str) or not key:
        return True
    if _is_file_or_camera_widget_key(key):
        return True
    if key.startswith("FormSubmitter:"):
        return True
    # ودجات text_area المقفلة: field_ta_{rev} وأزرار الحفظ/الاستعادة
    if "_ta_" in key or key.startswith("restore_auto_"):
        return True
    if key.startswith("procedures_save_") or key.startswith("procedures_restore_"):
        return True
    kl = key.lower()
    if "download" in kl or "form_submit" in kl:
        return True
    if "_btn" in kl or kl.endswith("_btn") or kl.startswith("btn_") or "btn" in kl or "button" in kl:
        return True
    if any(token in kl for token in ("uploader", "download", "formsubmitter", "camera", "data_editor")):
        return True
    if key.endswith("_editor") or "data_editor" in kl:
        return True
    if "file_uploader" in kl or "camera_input" in kl:
        return True
    if key.startswith("hijri_date_") or key.startswith("p1_acc_time_"):
        return True
    _d_parts = key.rsplit("_d_", 1)
    if len(_d_parts) == 2 and _d_parts[1].isdigit():
        return True
    if key.endswith(("_btn_today", "_btn_clear", "_sel_month_ui", "_sel_year_ui", "_manual_in", "_now_btn", "_clr_btn", "_apply_btn")):
        return True
    # مفاتيح منتقي الهجري الداخلية المرتبطة بودجات
    if key.endswith("_manual_in") or key.endswith("_sel_month_ui") or key.endswith("_sel_year_ui"):
        return True
    if "_lux_" in key:
        return True
    # *_is_manual بيانات (قفل النص) وليست ودجت؛ *_manual قديمة للهجري تُستثنى إن انتهت بـ _manual فقط دون is_
    if key.endswith("_manual") and not key.endswith("_is_manual"):
        return True
    if key in _WIDGET_ACCIDENT_KEYS:
        return True
    if key in _RESULTS_EXTRA_WIDGET_KEYS:
        return True
    if key in ("p1_acc_type_choice", "p1_acc_weather_choice"):
        return True
    return False


def _data_whitelist() -> frozenset:
    return frozenset(MEDIA_KEYS) | frozenset(TAB3_KEYS) | frozenset(_DATA_WHITELIST_EXTRA) | {FORM_SHADOW_KEY}


def _is_ephemeral_key(key: str) -> bool:
    if not isinstance(key, str) or not key:
        return True
    if _is_ui_widget_key(key):
        return True
    # المفاتيح المحمية (ظل التبويب3 والوسائط) لا تُعامل كزائلة أبداً
    if key in _PROTECTED_KEYS or key in TAB3_KEYS:
        return False
    if key in _EPHEMERAL_KEYS:
        return True
    if any(key.startswith(p) for p in _EPHEMERAL_PREFIXES):
        return True
    return False


def _is_blank_media(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    if isinstance(value, (list, dict, tuple)) and len(value) == 0:
        return True
    return False


def _pack_obj(obj: Any, depth: int = 0) -> Any:
    if depth > 7:
        return None
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, (bytes, bytearray)):
        return {"__b_kind__": "bytes", "data": bytes(obj)}
    if hasattr(obj, "getvalue") and hasattr(obj, "name"):
        try:
            raw = obj.getvalue()
            if hasattr(obj, "seek"):
                try:
                    obj.seek(0)
                except Exception:
                    pass
            return {
                "__b_kind__": "file",
                "name": getattr(obj, "name", "file.bin"),
                "type": getattr(obj, "type", "application/octet-stream"),
                "data": bytes(raw or b""),
            }
        except Exception:
            return None
    cls_mod = getattr(getattr(obj, "__class__", None), "__module__", "") or ""
    if cls_mod.startswith("PIL.") and hasattr(obj, "save"):
        try:
            buf = io.BytesIO()
            obj.save(buf, format="PNG")
            return {"__b_kind__": "pil", "data": buf.getvalue()}
        except Exception:
            return None
    if hasattr(obj, "to_dict"):
        try:
            return {"__b_kind__": "df", "records": obj.to_dict("records")}
        except Exception:
            pass
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            packed = _pack_obj(v, depth + 1)
            if packed is not None or v is None:
                out[str(k)] = packed
        return out
    if isinstance(obj, (list, tuple)):
        return [_pack_obj(x, depth + 1) for x in obj]
    if isinstance(obj, str) and obj.startswith("data:"):
        return obj
    try:
        json.dumps(obj, ensure_ascii=False, default=str)
        return obj
    except Exception:
        return None


class SavedUploadedFile(io.BytesIO):
    def __init__(self, data: bytes, name: str, mime_type: str = "application/octet-stream"):
        super().__init__(data)
        self._raw_data = data
        self.name = name or "attachment.bin"
        self.type = mime_type or "application/octet-stream"
        self.size = len(data)
        self.file_id = hashlib.md5((self.name + str(self.size)).encode("utf-8", "ignore")).hexdigest()

    def getvalue(self) -> bytes:
        return self._raw_data


def _unpack_obj(obj: Any, depth: int = 0) -> Any:
    if depth > 7:
        return obj
    if isinstance(obj, dict):
        kind = obj.get("__b_kind__")
        if kind == "bytes":
            return obj.get("data") or b""
        if kind == "file":
            return SavedUploadedFile(
                obj.get("data") or b"",
                obj.get("name", "file.bin"),
                obj.get("type", "application/octet-stream"),
            )
        if kind == "pil":
            try:
                from PIL import Image
                return Image.open(io.BytesIO(obj.get("data") or b""))
            except Exception:
                return None
        if kind == "df":
            try:
                import pandas as pd
                return pd.DataFrame(obj.get("records") or [])
            except Exception:
                return obj.get("records") or []
        return {k: _unpack_obj(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_unpack_obj(x, depth + 1) for x in obj]
    return obj


def _snapshot_media_explicit() -> dict:
    """لقطة صريحة لمفاتيح الكروكي/الجوي/الصور حتى لا تُسقط من الخزنة."""
    media = {}
    for key in MEDIA_KEYS:
        if key not in st.session_state:
            continue
        packed = _pack_obj(st.session_state.get(key))
        if packed is None and st.session_state.get(key) is not None:
            continue
        try:
            pickle.dumps(packed, protocol=4)
        except Exception:
            continue
        media[key] = packed
    return media


def _snapshot_tab3_explicit() -> dict:
    """لقطة صريحة لمفاتيح التبويب 3 والظل — لا تُحذف عند عدم العرض."""
    out = {}
    for key in TAB3_KEYS:
        if key not in st.session_state:
            continue
        packed = _pack_obj(st.session_state.get(key))
        if packed is None and st.session_state.get(key) is not None:
            continue
        try:
            pickle.dumps(packed, protocol=4)
        except Exception:
            continue
        out[key] = packed
    return out


_CORE_ACCIDENT_TEXT_KEYS = frozenset({
    "saved_acc_number",
    "saved_acc_location",
    "saved_acc_cause",
    "hijri_date",
    "p1_acc_date",
    "p1_acc_time",
})


def _safe_assign_session(key: str, value: Any) -> bool:
    """تعيين آمن لمفتاح بيانات فقط — لا يُعيَّن على مفاتيح الودجات."""
    ks = str(key)
    if _is_ui_widget_key(ks) or _is_ephemeral_key(ks):
        # رحّل القيم القديمة لرقم/موقع/سبب إلى saved_acc_*
        saved_key = _SAVED_ACC_KEY_MAP.get(ks)
        if saved_key and not (
            value is None or (isinstance(value, str) and not str(value).strip())
        ):
            try:
                st.session_state[saved_key] = value
                return True
            except Exception:
                return False
        return False
    try:
        st.session_state[ks] = value
        return True
    except Exception:
        return False


def _snapshot_session() -> dict:
    """لقطة whitelist للبيانات فقط — بلا button/download/form/data_editor/..."""
    snap = {}
    prev_session = {}
    if _STORE_FILE.exists():
        try:
            with open(_STORE_FILE, "rb") as fh:
                prev_payload = pickle.load(fh) or {}
            prev_session = prev_payload.get("session") or {}
            if not isinstance(prev_session, dict):
                prev_session = {}
        except Exception:
            prev_session = {}
    whitelist = _data_whitelist()
    # انقل قيم ودجات الحادث إلى saved_acc_* قبل اللقطة
    for widget_key, saved_key in _SAVED_ACC_KEY_MAP.items():
        widget_val = st.session_state.get(widget_key)
        if widget_val is not None and not (isinstance(widget_val, str) and not str(widget_val).strip()):
            st.session_state[saved_key] = widget_val
        elif saved_key not in st.session_state and widget_key in prev_session:
            prev_val = prev_session.get(widget_key)
            if prev_val is not None and not (isinstance(prev_val, str) and not str(prev_val).strip()):
                st.session_state[saved_key] = prev_val

    for ks in sorted(whitelist):
        if _is_ui_widget_key(ks):
            continue
        if ks not in st.session_state:
            # احتفظ بالقيمة السابقة للمفاتيح الأساسية إن فُرغت الجلسة
            if ks in _CORE_ACCIDENT_TEXT_KEYS and ks in prev_session:
                prev_val = prev_session.get(ks)
                if prev_val is not None and not (isinstance(prev_val, str) and not str(prev_val).strip()):
                    snap[ks] = prev_val
            continue
        value = st.session_state.get(ks)
        if ks in _CORE_ACCIDENT_TEXT_KEYS:
            blank_now = value is None or (isinstance(value, str) and not str(value).strip())
            if blank_now and ks in prev_session:
                prev_val = prev_session.get(ks)
                if prev_val is not None and not (isinstance(prev_val, str) and not str(prev_val).strip()):
                    snap[ks] = prev_val
                    continue
        packed = _pack_obj(value)
        if packed is None and value is not None:
            continue
        try:
            pickle.dumps(packed, protocol=4)
        except Exception:
            continue
        snap[ks] = packed
    snap = _normalize_mapping_tables(snap)
    snap.update(_snapshot_media_explicit())
    snap.update(_snapshot_tab3_explicit())
    return snap


def save_full_workspace(reason: str = "manual") -> bool:
    """يحفظ كل الحالة القابلة للتسلسل بما فيها الصور كـ bytes والكروكي/الجوي/التبويب3 صراحة."""
    try:
        _ensure_dir()
        # قبل الحفظ: لا تحذف أي مفاتيح غير معروضة — فقط التقط اللقطة
        snap = _snapshot_session()
        payload = {
            "version": 3,
            "reason": reason,
            "session": snap,
            "media": _snapshot_media_explicit(),
            "tab3": _snapshot_tab3_explicit(),
        }
        fd, tmp_path = tempfile.mkstemp(dir=str(_STORE_DIR), suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as fh:
                pickle.dump(payload, fh, protocol=4)
            os.replace(tmp_path, _STORE_FILE)
        except Exception:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise
        meta = {
            "reason": reason,
            "keys": len(snap),
            "has_sketch": bool(str(st.session_state.get("sketch_data_url") or "").startswith("data:")),
            "has_aerial": bool(str(st.session_state.get("aerial_sketch_data_url") or "").startswith("data:")),
            "has_asphalt_state": bool(st.session_state.get("_saved_asphalt_state")),
            "has_satellite_state": bool(
                st.session_state.get("_saved_satellite_state") or st.session_state.get("saved_satellite_state")
            ),
            "has_permanent_form": bool(st.session_state.get(FORM_SHADOW_KEY)),
            "has_tab3_texts": bool(str(st.session_state.get("accident_results") or "").strip()),
            "photos": len(st.session_state.get("gallery_photos") or []),
        }
        _META_FILE.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        st.session_state["_BAYYINAH_LAST_SAVE_REASON_"] = reason
        return True
    except Exception as error:
        try:
            st.error(f"تعذر الحفظ الكامل للمحطة: {error}")
        except Exception:
            pass
        return False


def _force_restore_keys(session: dict, extra: dict | None, keys) -> int:
    """استرجاع قسري لمفاتيح محددة دون حذف القيم الغنية الحالية."""
    restored = 0
    merged = dict(session or {})
    if isinstance(extra, dict):
        merged.update(extra)
    for key in keys:
        if key not in merged:
            continue
        if _is_file_or_camera_widget_key(str(key)):
            continue
        try:
            value = _unpack_obj(merged[key])
        except Exception:
            continue
        current = st.session_state.get(key) if key in st.session_state else None
        if key in st.session_state and not _is_blank_media(current):
            if _is_blank_media(value):
                continue
            if isinstance(current, str) and current.startswith("data:") and isinstance(value, str) and value.startswith("data:"):
                if len(value) <= len(current):
                    continue
            elif isinstance(current, dict) and current and isinstance(value, dict) and not value:
                continue
            elif key not in (
                "_saved_asphalt_state",
                "saved_asphalt_state",
                "_saved_satellite_state",
                "saved_satellite_state",
                FORM_SHADOW_KEY,
            ) and not (
                isinstance(current, str)
                and not current.startswith("data:")
                and isinstance(value, str)
                and value.startswith("data:")
            ):
                # لا تستبدل قيمة غير فارغة — إلا ظل النموذج حيث ندمج
                if key != FORM_SHADOW_KEY:
                    continue
        try:
            if key == FORM_SHADOW_KEY and isinstance(current, dict) and isinstance(value, dict):
                merged_shadow = dict(value)
                merged_shadow.update({k: v for k, v in current.items() if not _is_blank_media(v)})
                if _safe_assign_session(key, merged_shadow):
                    restored += 1
            else:
                if _safe_assign_session(key, value):
                    restored += 1
        except Exception:
            continue
    return restored


def _force_restore_media(session: dict, media: dict | None = None) -> int:
    """استرجاع قسري لمفاتيح الوسائط حتى لو وُجدت قيم فارغة في الجلسة."""
    restored = _force_restore_keys(session, media, MEDIA_KEYS)
    if str(st.session_state.get("aerial_sketch_data_url") or "").startswith("data:"):
        st.session_state["aerial_data_url"] = st.session_state.get("aerial_sketch_data_url")
    asphalt = st.session_state.get("_saved_asphalt_state") or st.session_state.get("saved_asphalt_state")
    if isinstance(asphalt, dict) and asphalt:
        st.session_state["_saved_asphalt_state"] = dict(asphalt)
        st.session_state["saved_asphalt_state"] = dict(asphalt)
    sat = st.session_state.get("_saved_satellite_state") or st.session_state.get("saved_satellite_state")
    if isinstance(sat, dict) and sat:
        st.session_state["_saved_satellite_state"] = dict(sat)
        st.session_state["saved_satellite_state"] = dict(sat)
    return restored


def _force_restore_tab3(session: dict, tab3: dict | None = None) -> int:
    """استرجاع قسري لمفاتيح التبويب3 والظل — لا حذف لمفاتيح غير المعروضة."""
    restored = _force_restore_keys(session, tab3, TAB3_KEYS)
    shadow = st.session_state.get(FORM_SHADOW_KEY)
    if isinstance(shadow, dict):
        for key, value in shadow.items():
            if key in TAB3_KEYS and key != FORM_SHADOW_KEY:
                if _is_ui_widget_key(str(key)):
                    continue
                if key not in st.session_state or _is_blank_media(st.session_state.get(key)):
                    if not _is_blank_media(value):
                        if _safe_assign_session(key, value):
                            restored += 1
    return restored


_PAGE1_DRAFT_PRIORITY_KEYS = frozenset({
    "hijri_date",
    "hijri_manual_date",
    "p1_acc_date",
    "p1_acc_time",
    "p1_acc_day",
    "p1_acc_month",
    "p1_acc_year",
    "p1_acc_location",
    "saved_acc_location",
    "acc_loc_value",
    "p1_acc_weather",
    "p1_acc_injuries",
    "p1_acc_deaths",
    "parties",
    "vehicles",
    "p1_parties_records",
    "p1_vehicles_records",
    "_persisted_companion_vehicles",
})


def workspace_store_mtime() -> float:
    try:
        if _STORE_FILE.exists():
            return float(_STORE_FILE.stat().st_mtime)
    except Exception:
        pass
    return 0.0


def _page1_autosave_mtime() -> float:
    """mtime لمسودة الصفحة الأولى المعزولة بالقسم ومعرّف المتصفح."""
    try:
        dept = get_active_dept_id()
        cid = str(st.session_state.get("browser_cid") or "local").strip() or "local"
        safe_cid = "".join(ch for ch in cid if ch.isalnum() or ch in "_-")[:48] or "local"
        named = tenant_root(dept) / f".p1_autosave_draft_{dept}_{safe_cid}.json"
        if named.exists():
            return float(named.stat().st_mtime)
        if dept == "ardah":
            legacy = _APP_ROOT / ".p1_autosave_draft.json"
            if legacy.exists():
                return float(legacy.stat().st_mtime)
    except Exception:
        pass
    return 0.0


def page1_draft_newer_than_store() -> bool:
    draft_mtime = _page1_autosave_mtime()
    store_mtime = workspace_store_mtime()
    return draft_mtime > 0 and draft_mtime > store_mtime


def restore_full_workspace() -> bool:
    """يسترجع whitelist البيانات فقط — بلا حلقة تعيين على كل session_state."""
    # الاستعادة من القرص مرة واحدة لكل جلسة فقط — لا قراءة pickle ثقيلة في كل rerun
    if st.session_state.get("_BAYYINAH_RESTORED_OK_"):
        return False
    st.session_state["_BAYYINAH_RESTORED_OK_"] = True
    if not _STORE_FILE.exists():
        return False
    try:
        with open(_STORE_FILE, "rb") as fh:
            payload = pickle.load(fh)
        session = (payload or {}).get("session") or {}
        media = (payload or {}).get("media") or {}
        tab3 = (payload or {}).get("tab3") or {}
        if not isinstance(session, dict):
            return False
        restored = 0
        whitelist = _data_whitelist()
        prefer_page1_draft = page1_draft_newer_than_store()
        for ks in whitelist:
            if ks in MEDIA_KEYS or ks in TAB3_KEYS:
                continue  # تُعالج قسرياً أدناه
            if prefer_page1_draft and ks in _PAGE1_DRAFT_PRIORITY_KEYS:
                continue
            if _is_ui_widget_key(ks):
                # رحّل القيم القديمة إن وُجدت
                if ks in _SAVED_ACC_KEY_MAP and ks in session:
                    try:
                        val = _unpack_obj(session[ks])
                    except Exception:
                        continue
                    if _safe_assign_session(ks, val):
                        restored += 1
                continue
            if ks not in session:
                continue
            if ks in st.session_state and not _is_blank_media(st.session_state.get(ks)):
                continue
            try:
                val = _unpack_obj(session[ks])
            except Exception:
                continue
            if _safe_assign_session(ks, val):
                restored += 1
        # ترحيل p1_acc_* القديمة → saved_acc_*
        for widget_key, saved_key in _SAVED_ACC_KEY_MAP.items():
            if prefer_page1_draft and saved_key in _PAGE1_DRAFT_PRIORITY_KEYS:
                continue
            if saved_key in st.session_state and not _is_blank_media(st.session_state.get(saved_key)):
                continue
            src = session.get(saved_key, session.get(widget_key))
            if src is None:
                continue
            try:
                val = _unpack_obj(src)
            except Exception:
                continue
            if not _is_blank_media(val):
                st.session_state[saved_key] = val
                restored += 1
        restored += _force_restore_media(session, media if isinstance(media, dict) else {})
        restored += _force_restore_tab3(session, tab3 if isinstance(tab3, dict) else {})
        _normalize_session_tables()
        return restored > 0
    except Exception:
        return False


def ensure_media_every_cycle() -> None:
    """معطّل: لا قراءة pickle/وسائط ثقيلة تلقائياً في كل دورة تشغيل."""
    return


def clear_full_workspace() -> None:
    """تصفير الحفظ المحلي — المسح فقط عند حادث جديد."""
    try:
        if _STORE_FILE.exists():
            _STORE_FILE.unlink()
        if _META_FILE.exists():
            _META_FILE.unlink()
    except Exception:
        pass
    for child in list(_STORE_DIR.glob("*")) if _STORE_DIR.exists() else []:
        try:
            if child.is_file():
                child.unlink()
        except Exception:
            pass
    for key in list(MEDIA_KEYS) + list(TAB3_KEYS):
        st.session_state.pop(key, None)
    st.session_state["_BAYYINAH_CLEAR_BROWSER_SKETCH_"] = True


def activate(app_file: str | None = None) -> None:
    """يُستدعى بعد set_page_config لاستعادة الحالة قبل بناء الواجهة (مرة واحدة لكل جلسة)."""
    _ensure_dir()
    restore_full_workspace()


def finalize_run() -> None:
    """معطّل: الحفظ فقط بزر 💾 اليدوي — لا كتابة تلقائية في نهاية كل rerun."""
    return


def on_tab_change() -> None:
    """معطّل: لا حفظ قرصي عند التنقل — ثبات التبويبات وسرعة لحظية."""
    return


# === أرشيف ملفات بيّنة (SQLite داخل قاعدة القسم الحالية) ===
_ARCHIVE_TABLE = "bayyinah_archive"
_ARCHIVE_COLUMNS = (
    "id",
    "title",
    "accident_number",
    "security_number",
    "party_names",
    "payload_json",
    "updated_at",
)
_ARCHIVE_SNAPSHOT_EXTRA_KEYS = (
    "p1_acc_number",
    "p1_acc_location",
    "p1_acc_cause",
    "p1_acc_type",
    "p1_acc_weather",
    "p1_acc_injuries",
    "p1_acc_deaths",
    "p1_acc_date",
    "p1_acc_time",
    "p1_parties_records",
    "p1_vehicles_records",
    "parties",
    "vehicles",
    "_persisted_companion_vehicles",
    "_persisted_vehicle_ownership",
    "sketch_data_url",
    "aerial_sketch_data_url",
    "aerial_data_url",
    "saved_opinion_text",
    "liability_html",
    "legal_opinion",
    "selected_articles",
    "accident_results",
    "technical_description",
)


def archive_db_path(dept_id: str | None = None) -> Path:
    """مسار SQLite الحالي للقسم: العارضة في الجذر، وغيرها داخل workspace_{id}."""
    dept = str(dept_id or _active_dept_id or "ardah").strip() or "ardah"
    if dept == "ardah":
        return _APP_ROOT / "bayyinah_ardah.db"
    return tenant_root(dept) / f"bayyinah_{dept}.db"


def _archive_now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _connect_archive(dept_id: str | None = None) -> sqlite3.Connection:
    db_path = archive_db_path(dept_id)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_archive_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_ARCHIVE_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL DEFAULT '',
            accident_number TEXT NOT NULL DEFAULT '',
            security_number TEXT NOT NULL DEFAULT '',
            party_names TEXT NOT NULL DEFAULT '',
            payload_json TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({_ARCHIVE_TABLE})").fetchall()}
    alters = {
        "title": "TEXT NOT NULL DEFAULT ''",
        "accident_number": "TEXT NOT NULL DEFAULT ''",
        "security_number": "TEXT NOT NULL DEFAULT ''",
        "party_names": "TEXT NOT NULL DEFAULT ''",
        "payload_json": "TEXT NOT NULL DEFAULT ''",
        "updated_at": "TEXT NOT NULL DEFAULT ''",
    }
    for column, decl in alters.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE {_ARCHIVE_TABLE} ADD COLUMN {column} {decl}")
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_bayyinah_archive_accident ON {_ARCHIVE_TABLE}(accident_number)"
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_bayyinah_archive_updated ON {_ARCHIVE_TABLE}(updated_at)"
    )


def init_archive_db(dept_id: str | None = None) -> Path:
    conn = _connect_archive(dept_id)
    try:
        _ensure_archive_schema(conn)
        conn.commit()
    finally:
        conn.close()
    try:
        _auto_migrate_legacy_once(dept_id)
    except Exception:
        pass
    return archive_db_path(dept_id)


def _to_json_safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        kind = obj.get("__b_kind__")
        if kind in ("bytes", "pil") and isinstance(obj.get("data"), (bytes, bytearray)):
            packed = dict(obj)
            packed["data"] = base64.b64encode(bytes(obj["data"])).decode("ascii")
            packed["__b64__"] = True
            return packed
        if kind == "file" and isinstance(obj.get("data"), (bytes, bytearray)):
            packed = dict(obj)
            packed["data"] = base64.b64encode(bytes(obj["data"])).decode("ascii")
            packed["__b64__"] = True
            return packed
        return {str(k): _to_json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_json_safe(v) for v in obj]
    if isinstance(obj, (bytes, bytearray)):
        return {"__b_kind__": "bytes", "data": base64.b64encode(bytes(obj)).decode("ascii"), "__b64__": True}
    return obj


def _from_json_safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        if obj.get("__b64__") and isinstance(obj.get("data"), str):
            restored = dict(obj)
            try:
                restored["data"] = base64.b64decode(obj["data"].encode("ascii"))
            except Exception:
                restored["data"] = b""
            restored.pop("__b64__", None)
            return restored
        return {k: _from_json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_from_json_safe(v) for v in obj]
    return obj


_PARTY_ID_COLUMN = "الهوية / الإقامة"
_VEHICLE_SERIAL_COLUMN = "الرقم التسلسلي"
_PARTY_ID_ALIASES = (
    "الهوية / الإقامة",
    "الهوية/الإقامة",
    "رقم الهوية",
    "الهوية",
    "رقم الهوية / الإقامة",
    "id_number",
    "national_id",
    "identity_number",
)
_VEHICLE_SERIAL_ALIASES = (
    "الرقم التسلسلي",
    "رقم التسلسل",
    "التسلسلي",
    "الرقم التسلسلي للمركبة",
    "serial_number",
    "sequence_number",
    "vehicle_serial",
)
_ARABIC_DIGIT_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_PARTY_TABLE_KEYS = ("parties", "p1_parties_records")
_VEHICLE_TABLE_KEYS = ("vehicles", "p1_vehicles_records")


def _clean_id_or_serial_text(value: Any) -> str:
    if value is None:
        return ""
    try:
        import math
        import pandas as pd

        missing = pd.isna(value)
        if bool(missing) and getattr(missing, "shape", None) is None:
            return ""
        if isinstance(value, float) and math.isnan(value):
            return ""
    except Exception:
        pass
    if isinstance(value, bool):
        text = str(value).strip()
    elif isinstance(value, int):
        text = str(value)
    elif isinstance(value, float):
        text = str(int(value)) if value.is_integer() else str(value).strip()
    else:
        text = str(value).strip()
    text = text.translate(_ARABIC_DIGIT_MAP).strip()
    if text.lower() in ("none", "nan", "<na>", "nat"):
        return ""
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    return text


def _first_alias_text(row: Any, aliases: tuple[str, ...]) -> str:
    if not isinstance(row, dict):
        return ""
    canonical = _clean_id_or_serial_text(row.get(aliases[0]))
    if canonical:
        return canonical
    for key in aliases[1:]:
        value = _clean_id_or_serial_text(row.get(key))
        if value:
            return value
    return ""


def _normalize_party_identity_row(row: Any) -> dict:
    item = dict(row) if isinstance(row, dict) else {}
    identity = _first_alias_text(item, _PARTY_ID_ALIASES)
    item[_PARTY_ID_COLUMN] = identity
    item["الهوية"] = identity
    return item


def _normalize_vehicle_serial_row(row: Any) -> dict:
    item = dict(row) if isinstance(row, dict) else {}
    item[_VEHICLE_SERIAL_COLUMN] = _first_alias_text(item, _VEHICLE_SERIAL_ALIASES)
    return item


def _normalize_party_rows(rows: Any) -> list:
    if not isinstance(rows, list):
        return []
    return [_normalize_party_identity_row(row) for row in rows if isinstance(row, dict)]


def _normalize_vehicle_rows(rows: Any) -> list:
    if not isinstance(rows, list):
        return []
    return [_normalize_vehicle_serial_row(row) for row in rows if isinstance(row, dict)]


def _normalize_mapping_tables(mapping: Any) -> Any:
    if not isinstance(mapping, dict):
        return mapping
    out = dict(mapping)
    for key in _PARTY_TABLE_KEYS:
        if key in out:
            packed = out.get(key)
            if isinstance(packed, dict) and packed.get("__b_kind__") == "df":
                packed = dict(packed)
                packed["records"] = _normalize_party_rows(packed.get("records") or [])
                out[key] = packed
            elif isinstance(packed, list):
                out[key] = _normalize_party_rows(packed)
    for key in _VEHICLE_TABLE_KEYS:
        if key in out:
            packed = out.get(key)
            if isinstance(packed, dict) and packed.get("__b_kind__") == "df":
                packed = dict(packed)
                packed["records"] = _normalize_vehicle_rows(packed.get("records") or [])
                out[key] = packed
            elif isinstance(packed, list):
                out[key] = _normalize_vehicle_rows(packed)
    nested = out.get("page1_data")
    if isinstance(nested, dict):
        out["page1_data"] = _normalize_mapping_tables(nested)
    session = out.get("session")
    if isinstance(session, dict):
        out["session"] = _normalize_mapping_tables(session)
    return out


def _normalize_session_tables() -> None:
    for key in _PARTY_TABLE_KEYS:
        rows = st.session_state.get(key)
        if isinstance(rows, list):
            try:
                st.session_state[key] = _normalize_party_rows(rows)
            except Exception:
                pass
    for key in _VEHICLE_TABLE_KEYS:
        rows = st.session_state.get(key)
        if isinstance(rows, list):
            try:
                st.session_state[key] = _normalize_vehicle_rows(rows)
            except Exception:
                pass


def _party_names_from_session() -> str:
    rows = st.session_state.get("p1_parties_records") or st.session_state.get("parties") or []
    names: list[str] = []
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("الاسم") or "").strip()
            if name and name not in names:
                names.append(name)
    if not names:
        for idx in range(1, 9):
            name = str(st.session_state.get(f"p1_party_name_{idx}") or "").strip()
            if name and name not in names:
                names.append(name)
    return " | ".join(names)


def _archive_accident_number() -> str:
    return str(
        st.session_state.get("p1_acc_number")
        or st.session_state.get("saved_acc_number")
        or ""
    ).strip()


def _archive_location() -> str:
    return str(
        st.session_state.get("p1_acc_location")
        or st.session_state.get("saved_acc_location")
        or st.session_state.get("acc_loc_value")
        or ""
    ).strip()


def _archive_security_number() -> str:
    for key in (
        "security_number",
        "p1_security_number",
        "saved_security_number",
        "acc_security_number",
    ):
        value = str(st.session_state.get(key) or "").strip()
        if value:
            return value
    return ""


def default_archive_title(accident_number: str = "", location: str = "") -> str:
    number = str(accident_number or _archive_accident_number() or "بدون رقم").strip() or "بدون رقم"
    place = str(location or _archive_location() or "بدون موقع").strip() or "بدون موقع"
    return f"حادث {number} — {place}"


def build_archive_payload() -> dict:
    """لقطة كاملة قابلة للحفظ في payload_json دون المساس بمسار pickle الحالي."""
    _normalize_session_tables()
    snap = _snapshot_session()
    for widget_key, saved_key in _SAVED_ACC_KEY_MAP.items():
        widget_val = st.session_state.get(widget_key)
        if widget_val is not None and not (isinstance(widget_val, str) and not str(widget_val).strip()):
            snap[saved_key] = widget_val
            snap[widget_key] = widget_val
        elif saved_key in st.session_state:
            snap[widget_key] = st.session_state.get(saved_key)
    for key in _ARCHIVE_SNAPSHOT_EXTRA_KEYS:
        if key not in st.session_state:
            continue
        packed = _pack_obj(st.session_state.get(key))
        if packed is None and st.session_state.get(key) is not None:
            continue
        snap[key] = packed
    snap = _normalize_mapping_tables(snap)
    return {
        "version": 1,
        "session": _to_json_safe(snap),
        "media": _to_json_safe(_snapshot_media_explicit()),
        "tab3": _to_json_safe(_snapshot_tab3_explicit()),
        "meta": {
            "accident_number": _archive_accident_number(),
            "location": _archive_location(),
            "security_number": _archive_security_number(),
            "party_names": _party_names_from_session(),
        },
    }


def save_archive_record(
    custom_title: str = "",
    open_archive_id: int | None = None,
    dept_id: str | None = None,
) -> int:
    """يحفظ أو يحدّث سجل الأرشيف. يحدّث المعرّف المفتوح أو نفس رقم الحادث غير الفارغ."""
    init_archive_db(dept_id)
    payload = build_archive_payload()
    accident_number = str(payload.get("meta", {}).get("accident_number") or "").strip()
    security_number = str(payload.get("meta", {}).get("security_number") or "").strip()
    party_names = str(payload.get("meta", {}).get("party_names") or "").strip()
    title = str(custom_title or "").strip() or default_archive_title(
        accident_number,
        str(payload.get("meta", {}).get("location") or ""),
    )
    blob = json.dumps(payload, ensure_ascii=False)
    now = _archive_now()
    target_id = None
    try:
        if open_archive_id:
            target_id = int(open_archive_id)
    except (TypeError, ValueError):
        target_id = None
    conn = _connect_archive(dept_id)
    try:
        _ensure_archive_schema(conn)
        if target_id:
            row = conn.execute(
                f"SELECT id FROM {_ARCHIVE_TABLE} WHERE id = ?",
                (target_id,),
            ).fetchone()
            if row is None:
                target_id = None
        if target_id is None and accident_number:
            row = conn.execute(
                f"""
                SELECT id FROM {_ARCHIVE_TABLE}
                WHERE accident_number = ?
                ORDER BY updated_at DESC, id DESC
                LIMIT 1
                """,
                (accident_number,),
            ).fetchone()
            if row is not None:
                target_id = int(row["id"])
        if target_id:
            conn.execute(
                f"""
                UPDATE {_ARCHIVE_TABLE}
                SET title = ?, accident_number = ?, security_number = ?,
                    party_names = ?, payload_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (title, accident_number, security_number, party_names, blob, now, target_id),
            )
            conn.commit()
            return int(target_id)
        cursor = conn.execute(
            f"""
            INSERT INTO {_ARCHIVE_TABLE} (
                title, accident_number, security_number, party_names, payload_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (title, accident_number, security_number, party_names, blob, now),
        )
        conn.commit()
        return int(cursor.lastrowid)
    finally:
        conn.close()


def list_archive_records(query: str = "", limit: int = 300, dept_id: str | None = None) -> list[dict]:
    init_archive_db(dept_id)
    text = str(query or "").strip()
    conn = _connect_archive(dept_id)
    try:
        _ensure_archive_schema(conn)
        if text:
            like = f"%{text}%"
            rows = conn.execute(
                f"""
                SELECT id, title, accident_number, security_number, party_names, updated_at
                FROM {_ARCHIVE_TABLE}
                WHERE title LIKE ?
                   OR accident_number LIKE ?
                   OR security_number LIKE ?
                   OR party_names LIKE ?
                   OR updated_at LIKE ?
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (like, like, like, like, like, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                f"""
                SELECT id, title, accident_number, security_number, party_names, updated_at
                FROM {_ARCHIVE_TABLE}
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_archive_record(record_id: int, dept_id: str | None = None) -> dict | None:
    init_archive_db(dept_id)
    conn = _connect_archive(dept_id)
    try:
        _ensure_archive_schema(conn)
        row = conn.execute(
            f"SELECT * FROM {_ARCHIVE_TABLE} WHERE id = ?",
            (int(record_id),),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    data = dict(row)
    try:
        payload = json.loads(str(data.get("payload_json") or "") or "{}")
    except json.JSONDecodeError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    data["payload"] = _from_json_safe(payload)
    return data


def delete_archive_record(record_id: int, dept_id: str | None = None) -> bool:
    init_archive_db(dept_id)
    conn = _connect_archive(dept_id)
    try:
        _ensure_archive_schema(conn)
        conn.execute(f"DELETE FROM {_ARCHIVE_TABLE} WHERE id = ?", (int(record_id),))
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        conn.close()


def apply_archive_payload(payload: dict) -> bool:
    """يسترجع لقطة الأرشيف إلى session_state قبل رسم الودجات."""
    if not isinstance(payload, dict):
        return False
    session = payload.get("session") or {}
    media = payload.get("media") or {}
    tab3 = payload.get("tab3") or {}
    merged: dict[str, Any] = {}
    if isinstance(session, dict):
        merged.update(session)
    if isinstance(media, dict):
        merged.update(media)
    if isinstance(tab3, dict):
        merged.update(tab3)
    restored = 0
    for key, raw in merged.items():
        ks = str(key)
        if _is_file_or_camera_widget_key(ks):
            continue
        allow_pre_widget = (
            ks in _WIDGET_ACCIDENT_KEYS
            or ks in _SAVED_ACC_KEY_MAP
            or ks.startswith("p1_")
            or ks in _ARCHIVE_SNAPSHOT_EXTRA_KEYS
        )
        if _is_ephemeral_key(ks) and not allow_pre_widget:
            continue
        try:
            value = _unpack_obj(_from_json_safe(raw))
        except Exception:
            continue
        try:
            st.session_state[ks] = value
            restored += 1
        except Exception:
            if _safe_assign_session(ks, value):
                restored += 1
    for widget_key, saved_key in _SAVED_ACC_KEY_MAP.items():
        saved_val = st.session_state.get(saved_key)
        if saved_val is None or (isinstance(saved_val, str) and not str(saved_val).strip()):
            continue
        try:
            st.session_state[widget_key] = saved_val
        except Exception:
            pass
    if str(st.session_state.get("aerial_sketch_data_url") or "").startswith("data:"):
        st.session_state["aerial_data_url"] = st.session_state.get("aerial_sketch_data_url")
    _normalize_session_tables()
    return restored > 0


# === ترحيل الملفات السابقة إلى أرشيف بيّنة ===
_LEGACY_BACKUP_DIR = _APP_ROOT / "_legacy_backup"
_AUTO_MIGRATION_NOTICES: dict[str, dict] = {}
_MIGRATION_LOCK = False
_LEGACY_SKIP_DIRS = {
    ".git",
    "__pycache__",
    "android-app",
    "_legacy_backup",
    ".devcontainer",
    "static",
    "docs",
    ".github",
    ".cursor",
    ".streamlit",
    "asphalt_studio_component",
    "satellite_studio_component",
    "node_modules",
    ".idea",
}
_LEGACY_SKIP_TABLES = {"departments", "sqlite_sequence", "settings", "active_sessions", "active_drafts"}


def consume_auto_migration_notice(dept_id: str | None = None) -> dict | None:
    dept = str(dept_id or _active_dept_id or "ardah").strip() or "ardah"
    return _AUTO_MIGRATION_NOTICES.pop(dept, None)


def _legacy_marker_path(dept_id: str | None = None) -> Path:
    dept = str(dept_id or _active_dept_id or "ardah").strip() or "ardah"
    return _LEGACY_BACKUP_DIR / f".auto_migrated_{dept}"


def _auto_migrate_legacy_once(dept_id: str | None = None) -> None:
    global _MIGRATION_LOCK
    if _MIGRATION_LOCK:
        return
    dept = str(dept_id or _active_dept_id or "ardah").strip() or "ardah"
    marker = _legacy_marker_path(dept)
    if marker.is_file():
        return
    _MIGRATION_LOCK = True
    try:
        result = migrate_legacy_files_to_archive(dept)
        if int(result.get("inserted") or 0) > 0:
            _AUTO_MIGRATION_NOTICES[dept] = result
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(_archive_now(), encoding="utf-8")
    finally:
        _MIGRATION_LOCK = False


def _backup_legacy_file(src: Path) -> bool:
    """ينسخ الملف الأصلي كما هو قبل قراءته. لا يستبدل نسخة احتياطية موجودة."""
    try:
        resolved = src.resolve()
    except OSError:
        return False
    backup_root = _LEGACY_BACKUP_DIR.resolve()
    try:
        resolved.relative_to(backup_root)
        return True
    except ValueError:
        pass
    try:
        relative = resolved.relative_to(_APP_ROOT.resolve())
    except ValueError:
        relative = Path("external") / src.name
    dest = backup_root / relative
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            shutil.copy2(resolved, dest)
        return dest.is_file()
    except OSError:
        return False


def _is_legacy_data_file(path: Path) -> bool:
    name = path.name.lower()
    if name.endswith((".db", ".sqlite", ".sqlite3", ".pkl", ".pickle")):
        return True
    if name.startswith(".p1_autosave_draft") or name.startswith("draft_"):
        return True
    return name in {
        ".bayyinah_saved_state.json",
        "bayyinah_saved_state.json",
        "bayyinah_autosave_draft.json",
        ".p1_autosave_draft.json",
        "permanent_form.json",
    }


def _iter_legacy_files(dept_id: str | None = None) -> list[Path]:
    dept = str(dept_id or _active_dept_id or "ardah").strip() or "ardah"
    root = _APP_ROOT if dept == "ardah" else tenant_root(dept)
    if not root.is_dir():
        return []
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            name
            for name in dirnames
            if name not in _LEGACY_SKIP_DIRS and not name.startswith("workspace_")
        ]
        for filename in filenames:
            path = Path(dirpath) / filename
            if _is_legacy_data_file(path):
                found.append(path)
    return found


def _legacy_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) == 0
    return False


def _merge_legacy_dict(newer: dict, older: dict) -> dict:
    merged = dict(newer)
    for key, value in older.items():
        if key not in merged or _legacy_blank(merged.get(key)):
            if not _legacy_blank(value):
                merged[key] = value
    return merged


def _stamp_from_path(path: Path, preferred: str = "") -> tuple[str, float]:
    try:
        fallback = float(path.stat().st_mtime)
    except OSError:
        fallback = datetime.now().timestamp()
    raw = str(preferred or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            parsed = datetime.strptime(raw[:19], fmt)
            return parsed.strftime("%Y-%m-%d %H:%M:%S"), parsed.timestamp()
        except ValueError:
            continue
    return datetime.fromtimestamp(fallback).strftime("%Y-%m-%d %H:%M:%S"), fallback


def _names_from_rows(rows: Any) -> list[str]:
    names: list[str] = []
    if not isinstance(rows, list):
        return names
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(
            row.get("الاسم")
            or row.get("name")
            or row.get("driver_name")
            or ""
        ).strip()
        if name and name not in names:
            names.append(name)
    return names


def _legacy_accident_bits(data: dict) -> dict[str, Any]:
    cover = data.get("cover") if isinstance(data.get("cover"), dict) else {}
    report = data.get("report") if isinstance(data.get("report"), dict) else {}
    number = ""
    for key in ("p1_acc_number", "saved_acc_number", "accident_number", "acc_number"):
        value = str(data.get(key) or "").strip()
        if value:
            number = value
            break
    if not number:
        number = str(cover.get("accident_number") or "").strip()
    location = ""
    for key in ("p1_acc_location", "saved_acc_location", "acc_loc_value", "location"):
        value = str(data.get(key) or "").strip()
        if value:
            location = value
            break
    if not location:
        location = str(report.get("location") or report.get("road_name") or "").strip()
    security = ""
    for key in ("security_number", "p1_security_number", "saved_security_number"):
        value = str(data.get(key) or "").strip()
        if value:
            security = value
            break
    if not security:
        security = str(cover.get("security_registry") or "").strip()
    party_rows = data.get("p1_parties_records") or data.get("parties") or []
    vehicle_rows = data.get("p1_vehicles_records") or data.get("vehicles") or []
    names = _names_from_rows(party_rows)
    if not names:
        for idx in range(1, 9):
            name = str(data.get(f"p1_party_name_{idx}") or "").strip()
            if name and name not in names:
                names.append(name)
    if not names:
        for part in str(data.get("party_names") or "").split("|"):
            name = part.strip()
            if name and name not in names:
                names.append(name)
    title = str(data.get("title") or "").strip()
    return {
        "accident_number": number,
        "location": location,
        "security_number": security,
        "party_names": " | ".join(names),
        "parties": party_rows if isinstance(party_rows, list) else [],
        "vehicles": vehicle_rows if isinstance(vehicle_rows, list) else [],
        "title": title,
    }


def _legacy_has_substance(bits: dict[str, Any]) -> bool:
    if str(bits.get("accident_number") or "").strip():
        return True
    if str(bits.get("location") or "").strip():
        return True
    if _names_from_rows(bits.get("parties")) or str(bits.get("party_names") or "").strip():
        return True
    vehicles = bits.get("vehicles") or []
    if isinstance(vehicles, list) and any(isinstance(row, dict) and any(str(v or "").strip() for v in row.values()) for row in vehicles):
        return True
    return False


def _map_estidlal_payload(payload: dict) -> dict:
    bits = _legacy_accident_bits(payload)
    parties = []
    for index, row in enumerate(bits["parties"], start=1):
        if not isinstance(row, dict):
            continue
        if "الاسم" in row:
            parties.append(_normalize_party_identity_row(row))
            continue
        parties.append(
            _normalize_party_identity_row(
                {
                    "الطرف": f"الطرف {index}",
                    "الاسم": str(row.get("name") or "").strip(),
                    "الهوية / الإقامة": _first_alias_text(row, _PARTY_ID_ALIASES),
                    "الهوية": _first_alias_text(row, _PARTY_ID_ALIASES),
                    "المشاركة": str(row.get("role") or "").strip(),
                    "الحالة": str(row.get("health_status") or "").strip(),
                    "التأهيل": str(row.get("license_type") or "").strip(),
                    "id_number": row.get("id_number"),
                    "national_id": row.get("national_id"),
                    "identity_number": row.get("identity_number"),
                }
            )
        )
    vehicles = []
    for index, row in enumerate(bits["vehicles"], start=1):
        if not isinstance(row, dict):
            continue
        if "نوع المركبة" in row or "رقم اللوحة" in row:
            vehicles.append(_normalize_vehicle_serial_row(row))
            continue
        vehicles.append(
            _normalize_vehicle_serial_row(
                {
                    "الطرف": f"الطرف {index}",
                    "نوع المركبة": str(row.get("vehicle_type") or row.get("make") or "").strip(),
                    "رقم اللوحة": str(row.get("plate") or "").strip(),
                    "الرقم التسلسلي": _first_alias_text(row, _VEHICLE_SERIAL_ALIASES),
                    "نوع الترخيص": "",
                    "التأمين": str(row.get("insurance_status") or "").strip(),
                    "ملكية المركبة": str(row.get("owner") or "").strip(),
                    "serial_number": row.get("serial_number"),
                    "sequence_number": row.get("sequence_number"),
                    "vehicle_serial": row.get("vehicle_serial"),
                }
            )
        )
    report = payload.get("report") if isinstance(payload.get("report"), dict) else {}
    sketch = payload.get("sketch") if isinstance(payload.get("sketch"), dict) else {}
    session = {
        "p1_acc_number": bits["accident_number"],
        "saved_acc_number": bits["accident_number"],
        "p1_acc_location": bits["location"],
        "saved_acc_location": bits["location"],
        "acc_loc_value": bits["location"],
        "p1_acc_cause": str(report.get("cause") or "").strip(),
        "saved_acc_cause": str(report.get("cause") or "").strip(),
        "p1_acc_date": str(report.get("accident_date") or "").strip(),
        "p1_acc_time": str(report.get("accident_time") or "").strip(),
        "p1_acc_injuries": report.get("injuries_count") or 0,
        "p1_acc_deaths": report.get("deaths_count") or 0,
        "p1_parties_records": parties,
        "parties": parties,
        "p1_vehicles_records": vehicles,
        "vehicles": vehicles,
        "accident_results": str(report.get("results_text") or "").strip(),
        "technical_description": str(report.get("narrative") or "").strip(),
        "security_number": bits["security_number"],
        "sketch_data_url": str(sketch.get("image_data_uri") or "").strip(),
        "estidlal_payload": payload,
    }
    return {key: value for key, value in session.items() if not _legacy_blank(value)}


def _split_legacy_document(data: Any) -> list[dict]:
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if not isinstance(data, dict):
        return []
    nested = data.get("payload") or data.get("payload_json")
    if isinstance(nested, str):
        try:
            nested = json.loads(nested)
        except json.JSONDecodeError:
            nested = None
    if isinstance(nested, dict) and any(key in nested for key in ("session", "cover", "p1_acc_number")):
        return [nested]
    return [data]


def _candidate_from_document(data: dict, source: str, stamp: str, sort_ts: float) -> dict | None:
    session: dict[str, Any] = {}
    media: dict[str, Any] = {}
    tab3: dict[str, Any] = {}
    if isinstance(data.get("session"), dict) or isinstance(data.get("media"), dict) or isinstance(data.get("tab3"), dict):
        session = dict(data.get("session") or {})
        media = dict(data.get("media") or {})
        tab3 = dict(data.get("tab3") or {})
        flat = {}
        flat.update(session)
        flat.update(media)
        flat.update(tab3)
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        flat.update(meta)
    elif isinstance(data.get("cover"), dict) or isinstance(data.get("report"), dict):
        session = _map_estidlal_payload(data)
        flat = dict(session)
    else:
        session = dict(data)
        flat = dict(session)
    session = _normalize_mapping_tables(session)
    flat = _normalize_mapping_tables(flat)
    bits = _legacy_accident_bits(flat)
    if not _legacy_has_substance(bits):
        return None
    if not bits["title"]:
        bits["title"] = default_archive_title(bits["accident_number"], bits["location"])
    richness = sum(1 for value in list(session.values()) + list(media.values()) + list(tab3.values()) if not _legacy_blank(value))
    return {
        "accident_number": bits["accident_number"],
        "location": bits["location"],
        "security_number": bits["security_number"],
        "party_names": bits["party_names"],
        "title": bits["title"],
        "updated_at": stamp,
        "sort_ts": sort_ts,
        "session": session,
        "media": media,
        "tab3": tab3,
        "source": source,
        "richness": richness,
        "group_key": bits["accident_number"] or f"#{bits['location']}|{bits['party_names']}",
    }


def _candidates_from_json_file(path: Path) -> list[dict]:
    if not _backup_legacy_file(path):
        return []
    stamp, sort_ts = _stamp_from_path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return []
    found = []
    for document in _split_legacy_document(data):
        item = _candidate_from_document(document, str(path), stamp, sort_ts)
        if item:
            found.append(item)
    return found


def _candidates_from_pickle_file(path: Path) -> list[dict]:
    if not _backup_legacy_file(path):
        return []
    stamp, sort_ts = _stamp_from_path(path)
    try:
        with path.open("rb") as handle:
            data = pickle.load(handle)
    except (OSError, pickle.UnpicklingError, EOFError, AttributeError, ModuleNotFoundError):
        return []
    found = []
    for document in _split_legacy_document(data):
        item = _candidate_from_document(document, str(path), stamp, sort_ts)
        if item:
            found.append(item)
    return found


def _candidates_from_sqlite_file(path: Path) -> list[dict]:
    if not _backup_legacy_file(path):
        return []
    file_stamp, file_ts = _stamp_from_path(path)
    found: list[dict] = []
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        return found
    conn.row_factory = sqlite3.Row
    try:
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            if table in _LEGACY_SKIP_TABLES or table.startswith("sqlite_"):
                continue
            columns = [row[1] for row in conn.execute(f"PRAGMA table_info([{table}])")]
            if not columns:
                continue
            payload_col = next((name for name in ("payload_json", "payload") if name in columns), "")
            rows = conn.execute(f"SELECT * FROM [{table}]").fetchall()
            for row in rows:
                record = {key: row[key] for key in row.keys()}
                stamp, sort_ts = _stamp_from_path(path, str(record.get("updated_at") or file_stamp))
                if not str(record.get("updated_at") or "").strip():
                    stamp, sort_ts = file_stamp, file_ts
                document = None
                if payload_col:
                    document = _loads_legacy_json(record.get(payload_col))
                if isinstance(document, dict):
                    if record.get("accident_number") and "accident_number" not in document and "session" not in document:
                        document["accident_number"] = record.get("accident_number")
                    if record.get("title") and not document.get("title"):
                        document["title"] = record.get("title")
                    if record.get("security_number") and "security_number" not in document:
                        document["security_number"] = record.get("security_number")
                    if record.get("party_names") and "party_names" not in document:
                        document["party_names"] = record.get("party_names")
                else:
                    document = {key: value for key, value in record.items() if key not in {"payload", "payload_json"}}
                if not isinstance(document, dict):
                    continue
                item = _candidate_from_document(document, f"{path}#{table}", stamp, sort_ts)
                if item:
                    found.append(item)
    except sqlite3.Error:
        return found
    finally:
        conn.close()
    return found


def _loads_legacy_json(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def _collect_legacy_candidates(dept_id: str | None = None) -> tuple[list[dict], int]:
    candidates: list[dict] = []
    backed = 0
    for path in _iter_legacy_files(dept_id):
        before = path
        if not before.is_file():
            continue
        suffix = path.suffix.lower()
        batch: list[dict] = []
        if suffix in {".db", ".sqlite", ".sqlite3"}:
            batch = _candidates_from_sqlite_file(path)
        elif suffix in {".pkl", ".pickle"}:
            batch = _candidates_from_pickle_file(path)
        elif suffix == ".json" or path.name.startswith(".p1_autosave_draft") or path.name.startswith("draft_"):
            batch = _candidates_from_json_file(path)
        if (_LEGACY_BACKUP_DIR / path.resolve().relative_to(_APP_ROOT.resolve())).exists():
            backed += 1
        candidates.extend(batch)
    return candidates, backed


def _existing_archive_keys(dept_id: str | None = None) -> set[str]:
    keys: set[str] = set()
    conn = _connect_archive(dept_id)
    try:
        _ensure_archive_schema(conn)
        rows = conn.execute(
            f"SELECT accident_number, party_names, title FROM {_ARCHIVE_TABLE}"
        ).fetchall()
    finally:
        conn.close()
    for row in rows:
        number = str(row["accident_number"] or "").strip()
        if number:
            keys.add(number)
            continue
        title = str(row["title"] or "")
        location = title.split("—", 1)[1].strip() if "—" in title else title.strip()
        keys.add(f"#{location}|{str(row['party_names'] or '').strip()}")
    return keys


def _group_legacy_candidates(candidates: list[dict]) -> list[dict]:
    grouped: dict[str, list[dict]] = {}
    for item in candidates:
        grouped.setdefault(str(item["group_key"]), []).append(item)
    merged_rows = []
    for items in grouped.values():
        ordered = sorted(items, key=lambda item: (float(item["sort_ts"]), int(item["richness"])), reverse=True)
        base = ordered[0]
        session = dict(base["session"])
        media = dict(base["media"])
        tab3 = dict(base["tab3"])
        for older in ordered[1:]:
            session = _merge_legacy_dict(session, older["session"])
            media = _merge_legacy_dict(media, older["media"])
            tab3 = _merge_legacy_dict(tab3, older["tab3"])
        flat = {}
        flat.update(session)
        flat.update(media)
        flat.update(tab3)
        bits = _legacy_accident_bits(flat)
        number = bits["accident_number"] or base["accident_number"]
        location = bits["location"] or base["location"]
        parties = bits["party_names"] or base["party_names"]
        security = bits["security_number"] or base["security_number"]
        title = base["title"] or default_archive_title(number, location)
        merged_rows.append(
            {
                "group_key": base["group_key"] if number else f"#{location}|{parties}",
                "accident_number": number,
                "location": location,
                "security_number": security,
                "party_names": parties,
                "title": title if title else default_archive_title(number, location),
                "updated_at": base["updated_at"],
                "session": session,
                "media": media,
                "tab3": tab3,
                "source": base["source"],
            }
        )
    return merged_rows


def _insert_legacy_archive_row(row: dict, dept_id: str | None = None) -> bool:
    payload = {
        "version": 1,
        "session": _to_json_safe(row["session"]),
        "media": _to_json_safe(row["media"]),
        "tab3": _to_json_safe(row["tab3"]),
        "meta": {
            "accident_number": row["accident_number"],
            "location": row["location"],
            "security_number": row["security_number"],
            "party_names": row["party_names"],
            "legacy_source": row["source"],
        },
    }
    blob = json.dumps(payload, ensure_ascii=False, default=str)
    conn = _connect_archive(dept_id)
    try:
        _ensure_archive_schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        number = str(row["accident_number"] or "").strip()
        if number:
            existing = conn.execute(
                f"SELECT id FROM {_ARCHIVE_TABLE} WHERE accident_number = ? LIMIT 1",
                (number,),
            ).fetchone()
            if existing is not None:
                conn.rollback()
                return False
        cursor = conn.execute(
            f"""
            INSERT INTO {_ARCHIVE_TABLE} (
                title, accident_number, security_number, party_names, payload_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                row["title"],
                number,
                str(row["security_number"] or ""),
                str(row["party_names"] or ""),
                blob,
                str(row["updated_at"] or _archive_now()),
            ),
        )
        conn.commit()
        return cursor.lastrowid is not None
    except sqlite3.Error:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        return False
    finally:
        conn.close()


def migrate_legacy_files_to_archive(dept_id: str | None = None) -> dict:
    """ينسخ الملفات السابقة ثم يدرج كل حادث غير موجود مرة واحدة بأحدث نسخة مكتملة."""
    global _MIGRATION_LOCK
    owned_lock = not _MIGRATION_LOCK
    if owned_lock:
        _MIGRATION_LOCK = True
    try:
        candidates, backed_up = _collect_legacy_candidates(dept_id)
        existing = _existing_archive_keys(dept_id)
        inserted_numbers: list[str] = []
        skipped = 0
        for row in _group_legacy_candidates(candidates):
            key = str(row["accident_number"] or "").strip() or str(row["group_key"])
            if key in existing:
                skipped += 1
                continue
            if _insert_legacy_archive_row(row, dept_id):
                existing.add(key)
                inserted_numbers.append(str(row["accident_number"] or row["title"]))
            else:
                skipped += 1
        return {
            "inserted": len(inserted_numbers),
            "inserted_accidents": inserted_numbers,
            "scanned": len(candidates),
            "backed_up_files": backed_up,
            "skipped_duplicates": skipped,
        }
    finally:
        if owned_lock:
            _MIGRATION_LOCK = False


def import_external_archive_bytes(data: bytes, filename: str, dept_id: str | None = None) -> dict:
    """يحفظ نسخة الملف الخارجي أولاً ثم يستورد حوادثه إلى أرشيف القسم الحالي."""
    safe_name = Path(str(filename or "external.bin")).name or "external.bin"
    dest = _LEGACY_BACKUP_DIR / "external" / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{safe_name}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    suffix = dest.suffix.lower()
    if suffix in {".db", ".sqlite", ".sqlite3"}:
        candidates = _candidates_from_sqlite_file(dest)
    elif suffix == ".json":
        candidates = _candidates_from_json_file(dest)
    else:
        return {"inserted": 0, "error": "امتداد الملف غير مدعوم. استخدم .db أو .json."}
    existing = _existing_archive_keys(dept_id)
    inserted_numbers: list[str] = []
    for row in _group_legacy_candidates(candidates):
        key = str(row["accident_number"] or "").strip() or str(row["group_key"])
        if key in existing:
            continue
        if _insert_legacy_archive_row(row, dept_id):
            existing.add(key)
            inserted_numbers.append(str(row["accident_number"] or row["title"]))
    return {
        "inserted": len(inserted_numbers),
        "inserted_accidents": inserted_numbers,
        "scanned": len(candidates),
    }
