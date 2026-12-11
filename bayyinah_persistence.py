"""حفظ/استرجاع كامل لحالة بينة في مجلد محلي مخفي (.bayyinah_persistence/)."""
from __future__ import annotations

import hashlib
import io
import json
import os
import pickle
import tempfile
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
    "kroky_image",
    "kroky",
    "sketch_image",
    "sketch_b64",
    "_saved_asphalt_state",
    "saved_asphalt_state",
    "_saved_satellite_state",
    "saved_satellite_state",
    "gallery_photos",
    "accident_photos_data",
    "photos",
    "images",
    "uploaded_photos",
    "deleted_photo_ids",
    "deleted_photo_fingerprints",
    "uploaded_ids",
    "processed_file_keys",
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
    if "_btn_" in kl or kl.endswith("_btn") or kl.startswith("btn_") or "button" in kl:
        return True
    if key.endswith("_editor") or "data_editor" in kl:
        return True
    if "file_uploader" in kl or "camera_input" in kl:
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
    if isinstance(obj, set):
        return [_pack_obj(x, depth + 1) for x in sorted((str(i) for i in obj), key=str)]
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


def _normalize_gallery_entry_local(entry: Any, index: int = 0) -> dict | None:
    """تطبيع عنصر صورة داخل الخزنة إلى {id,b64,caption}."""
    if isinstance(entry, dict):
        b64 = ""
        for key in ("b64", "base64", "image", "data", "src", "data_url", "url", "photo", "img"):
            val = entry.get(key)
            if isinstance(val, str) and val.startswith("data:image/"):
                b64 = val
                break
            if isinstance(val, (bytes, bytearray)) and val:
                try:
                    b64 = "data:image/jpeg;base64," + __import__("base64").b64encode(bytes(val)).decode("ascii")
                    break
                except Exception:
                    continue
        if not b64:
            return None
        eid = str(entry.get("id") or entry.get("uid") or entry.get("key") or f"restored_{index}").strip()
        caption = str(entry.get("caption") or entry.get("comment") or entry.get("note") or "").strip()
        return {"id": eid or f"restored_{index}", "b64": b64, "caption": caption}
    if isinstance(entry, str) and entry.startswith("data:image/"):
        return {"id": f"restored_{index}", "b64": entry, "caption": ""}
    if isinstance(entry, (bytes, bytearray)) and entry:
        try:
            b64 = "data:image/jpeg;base64," + __import__("base64").b64encode(bytes(entry)).decode("ascii")
            return {"id": f"restored_{index}", "b64": b64, "caption": ""}
        except Exception:
            return None
    return None


def _merge_gallery_from_sources(*sources) -> list:
    merged = []
    by_id = {}
    for source in sources:
        if not isinstance(source, list):
            continue
        for idx, item in enumerate(source):
            norm = _normalize_gallery_entry_local(item, idx)
            if not norm:
                continue
            prev = by_id.get(norm["id"])
            if prev is None:
                by_id[norm["id"]] = norm
                merged.append(norm)
                continue
            if len(norm.get("b64") or "") > len(prev.get("b64") or ""):
                prev["b64"] = norm["b64"]
            if norm.get("caption") and not prev.get("caption"):
                prev["caption"] = norm["caption"]
    return merged


def _force_restore_media(session: dict, media: dict | None = None) -> int:
    """استرجاع قسري لمفاتيح الوسائط حتى لو وُجدت قيم فارغة في الجلسة."""
    restored = _force_restore_keys(session, media, MEDIA_KEYS)
    # دمج قوائم الصور من المفاتيح القديمة/الجديدة بدل استبدال خاطئ
    merged_sources = []
    for bag in (media, session):
        if not isinstance(bag, dict):
            continue
        for key in ("gallery_photos", "accident_photos_data", "photos", "images", "uploaded_photos"):
            raw = bag.get(key)
            try:
                unpacked = _unpack_obj(raw) if raw is not None else None
            except Exception:
                unpacked = raw
            if isinstance(unpacked, list):
                merged_sources.append(unpacked)
    current = st.session_state.get("gallery_photos")
    if isinstance(current, list):
        merged_sources.append(current)
    gallery = _merge_gallery_from_sources(*merged_sources)
    if gallery:
        st.session_state["gallery_photos"] = gallery
        st.session_state["accident_photos_data"] = list(gallery)
        st.session_state["photos"] = list(gallery)
        st.session_state["images"] = list(gallery)
        restored += 1
    # ترحيل مفاتيح الكروكي القديمة
    for legacy_key in ("kroky_image", "kroky", "sketch_image", "sketch_b64"):
        val = None
        if isinstance(media, dict) and legacy_key in media:
            val = media.get(legacy_key)
        elif isinstance(session, dict) and legacy_key in session:
            val = session.get(legacy_key)
        try:
            val = _unpack_obj(val) if val is not None else None
        except Exception:
            pass
        if isinstance(val, str) and val.startswith("data:image/"):
            current_sketch = str(st.session_state.get("sketch_data_url") or "")
            if (not current_sketch.startswith("data:image/")) or len(val) > len(current_sketch):
                st.session_state["sketch_data_url"] = val
                restored += 1
            break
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
                if key not in st.session_state or _is_blank_media(st.session_state.get(key)):
                    if not _is_blank_media(value):
                        st.session_state[key] = value
                        restored += 1
    return restored


def restore_full_workspace() -> bool:
    """يسترجع whitelist البيانات فقط — بلا حلقة تعيين على كل session_state."""
    first = not st.session_state.get("_BAYYINAH_RESTORED_OK_")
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
        if first:
            for ks in whitelist:
                if ks in MEDIA_KEYS or ks in TAB3_KEYS:
                    continue  # تُعالج قسرياً أدناه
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
        return restored > 0
    except Exception:
        return False


def ensure_media_every_cycle() -> None:
    """استرجاع الوسائط والتبويب3 في كل دورة — دون حذف مفاتيح غير معروضة."""
    if st.session_state.get("_BAYYINAH_SKIP_AUTOSAVE_"):
        return
    if not _STORE_FILE.exists():
        return
    try:
        with open(_STORE_FILE, "rb") as fh:
            payload = pickle.load(fh)
        session = (payload or {}).get("session") or {}
        media = (payload or {}).get("media") or {}
        tab3 = (payload or {}).get("tab3") or {}
        _force_restore_media(session if isinstance(session, dict) else {}, media if isinstance(media, dict) else {})
        _force_restore_tab3(session if isinstance(session, dict) else {}, tab3 if isinstance(tab3, dict) else {})
    except Exception:
        pass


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
    # امسح أيضاً المسودة النشطة للعارضة إن وُجدت (لا تُمسح إلا مع حادث جديد)
    try:
        if get_active_dept_id() == "ardah":
            active_draft = _APP_ROOT / "active_draft_aridah.json"
            if active_draft.is_file():
                active_draft.unlink()
    except Exception:
        pass
    for key in list(MEDIA_KEYS) + list(TAB3_KEYS):
        st.session_state.pop(key, None)
    st.session_state["_BAYYINAH_CLEAR_BROWSER_SKETCH_"] = True


def activate(app_file: str | None = None) -> None:
    """يُستدعى بعد set_page_config لاستعادة الحالة قبل بناء الواجهة."""
    _ensure_dir()
    restore_full_workspace()
    ensure_media_every_cycle()


def finalize_run() -> None:
    """حفظ تلقائي خفيف في نهاية كل تشغيل (تنقل تبويبات/إعادة رسم)."""
    if st.session_state.get("_BAYYINAH_SKIP_AUTOSAVE_"):
        return
    if not (
        st.session_state.get("saved_acc_number")
        or st.session_state.get("p1_acc_number")
        or st.session_state.get("parties")
        or st.session_state.get("sketch_data_url")
        or st.session_state.get("aerial_sketch_data_url")
        or st.session_state.get("_saved_asphalt_state")
        or st.session_state.get("gallery_photos")
        or st.session_state.get("selected_articles")
        or st.session_state.get(FORM_SHADOW_KEY)
        or st.session_state.get("accident_results")
    ):
        return
    save_full_workspace(reason="autosave")
    # مرآة JSON للمسودة النشطة (العارضة) بجانب خزنة pickle
    try:
        if get_active_dept_id() == "ardah":
            # فضّل آلية persist_active_draft_aridah من وحدة التشغيل (تشمل Base64)
            try:
                import sys
                _app_mod = sys.modules.get("__main__")
                if _app_mod is None or not hasattr(_app_mod, "persist_active_draft_aridah"):
                    _app_mod = sys.modules.get("app")
                if _app_mod is not None and hasattr(_app_mod, "persist_active_draft_aridah"):
                    _app_mod.persist_active_draft_aridah(reason="persistence_autosave")
                    return
            except Exception:
                pass
            gallery = st.session_state.get("gallery_photos") or st.session_state.get("accident_photos_data") or []
            mirror = {
                "saved_acc_number": st.session_state.get("saved_acc_number") or st.session_state.get("p1_acc_number"),
                "saved_acc_location": st.session_state.get("saved_acc_location") or st.session_state.get("p1_acc_location"),
                "saved_acc_cause": st.session_state.get("saved_acc_cause") or st.session_state.get("p1_acc_cause"),
                "parties": st.session_state.get("parties"),
                "vehicles": st.session_state.get("vehicles"),
                "selected_articles": st.session_state.get("selected_articles"),
                "selected_article_parties": st.session_state.get("selected_article_parties"),
                "accident_results": st.session_state.get("accident_results"),
                "technical_description": st.session_state.get("technical_description"),
                "p1_reasons": st.session_state.get("p1_reasons"),
                "p2_reasons": st.session_state.get("p2_reasons"),
                "liability_ratio_select": st.session_state.get("liability_ratio_select"),
                "gallery_photos": gallery,
                "accident_photos_data": gallery,
                "sketch_data_url": st.session_state.get("sketch_data_url") or "",
                "aerial_sketch_data_url": st.session_state.get("aerial_sketch_data_url") or st.session_state.get("aerial_data_url") or "",
                "active_draft_kind": "aridah",
                "active_draft_reason": "persistence_autosave",
            }
            active_path = _APP_ROOT / "active_draft_aridah.json"
            if not active_path.exists():
                active_path.write_text(json.dumps(mirror, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    except Exception:
        pass


def on_tab_change() -> None:
    """يُربط بـ on_change لراديو التبويبات — يحفظ دون مسح مفاتيح التبويب3 أو الصور."""
    # لا تحذف مفاتيح غير المعروضة؛ فقط احفظ اللقطة
    save_full_workspace(reason="tab_change")
