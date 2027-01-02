import html
import streamlit as st
import streamlit.components.v1 as components
import pandas as pd
from PIL import Image, ImageDraw, ImageFont, ImageOps
import io
import base64
import hashlib
import hmac
import os
import json
import re
import math
import secrets
import tempfile
import time
from datetime import date, datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

# === DEPARTMENTS_CONFIG (multi-tenant PIN login) ===
DEPARTMENTS_CONFIG = {
    "ardah": {
        "name": "قسم مرور محافظة العارضة",
        "pin": "4411",
        "default_region": "إدارة مرور منطقة جازان",
        "default_dept": "قسم مرور محافظة العارضة",
        "manager_title": "مدير قسم مرور محافظة العارضة",
    },
    "taif": {
        "name": "إدارة مرور محافظة الطائف",
        "pin": "2030",
        "default_region": "إدارة مرور منطقة مكة المكرمة",
        "default_dept": "إدارة مرور محافظة الطائف - شعبة الحوادث",
        "manager_title": "مدير شعبة الحوادث / مدير القسم",
    },
    "ahad_masarihah": {
        "name": "شعبة مرور أحد المسارحة",
        "pin": "9999",
        "default_region": "إدارة مرور منطقة جازان",
        "default_dept": "شعبة مرور أحد المسارحة",
        "manager_title": "مدير شعبة مرور أحد المسارحة",
        "manager_report_title": "مدير شعبة مرور أحد المسارحة",
    },
}
# سر توقيع جلسة الدخول (ليس PIN) — يُفضَّل من البيئة، وإلا ثابت محلي مستقر.
_BAYYINAH_AUTH_SECRET = (
    os.environ.get("BAYYINAH_AUTH_SECRET")
    or "bayyinah-stable-local-auth-secret-v1-not-a-pin"
)
_APP_DIR = Path(__file__).resolve().parent
KSA_TZ = timezone(timedelta(hours=3))
_AUTH_SESSION_KEYS = frozenset({
    "active_dept_id",
    "browser_cid",
    "_auth_verified_ok",
})

def _fmt_ratio_rtl(opt):
    import re as _re
    s = str(opt or "")
    if "|" in s and "الطرف الأول" in s and "الطرف الثاني" in s:
        p_a, p_b = s.split("|", 1)
        s1, s2 = (p_a, p_b) if "الطرف الأول" in p_a else (p_b, p_a)
        m1, m2 = _re.search(r"\d+", s1), _re.search(r"\d+", s2)
        if m1 and m2:
            return f"\u200fالطرف الأول ({m1.group(0)}%)  |  الطرف الثاني ({m2.group(0)}%)\u200f"
    return f"\u200f{s}\u200f"

def _tenant_root(dept_id: str | None = None) -> Path:
    """ardah يحتفظ بجذر المشروع (مسارات قديمة)؛ الطائف وغيره تحت workspace_{id}/."""
    dept = str(dept_id or st.session_state.get("active_dept_id") or "ardah").strip() or "ardah"
    if dept == "ardah":
        return _APP_DIR
    root = _APP_DIR / f"workspace_{dept}"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return root


def get_dept_archive_db_path(dept_id: str | None = None) -> Path:
    """ملف SQLite مستقل لكل قسم. العارضة تبقى على مساراتها القديمة بلا نقل أرشيف."""
    dept = str(dept_id or "ardah").strip() or "ardah"
    if dept == "ardah":
        return _APP_DIR / "bayyinah_ardah.db"
    return _tenant_root(dept) / f"bayyinah_{dept}.db"


def _reserve_ahad_login_pin() -> None:
    """الرمز 9999 حصري لشعبة أحد المسارحة. أي صلاحية قديمة تستخدمه تنتقل إلى 8888."""
    reserved = "9999"
    replacement = "8888"
    for dept_id, cfg in DEPARTMENTS_CONFIG.items():
        if dept_id == "ahad_masarihah":
            cfg["pin"] = reserved
            continue
        if str(cfg.get("pin") or "") == reserved:
            cfg["pin"] = replacement


def _upsert_department_row(db_path: Path, dept_id: str, cfg: dict) -> None:
    import sqlite3

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS departments (
                dept_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                pin TEXT NOT NULL,
                default_region TEXT NOT NULL,
                default_dept TEXT NOT NULL,
                manager_title TEXT NOT NULL,
                archive_db TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO departments (
                dept_id, name, pin, default_region, default_dept, manager_title, archive_db
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(dept_id) DO UPDATE SET
                name = excluded.name,
                pin = excluded.pin,
                default_region = excluded.default_region,
                default_dept = excluded.default_dept,
                manager_title = excluded.manager_title,
                archive_db = excluded.archive_db
            """,
            (
                dept_id,
                str(cfg.get("name") or dept_id),
                str(cfg.get("pin") or ""),
                str(cfg.get("default_region") or ""),
                str(cfg.get("default_dept") or ""),
                str(cfg.get("manager_report_title") or cfg.get("manager_title") or ""),
                str(get_dept_archive_db_path(dept_id)),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def sync_department_databases() -> None:
    """يدرج الأقسام في SQLite عند التشغيل دون مسح أرشيف قائم."""
    _reserve_ahad_login_pin()
    registry = _APP_DIR / ".bayyinah_departments.db"
    try:
        for dept_id, cfg in DEPARTMENTS_CONFIG.items():
            _upsert_department_row(registry, dept_id, cfg)
            if dept_id != "ardah":
                _upsert_department_row(get_dept_archive_db_path(dept_id), dept_id, cfg)
    except Exception:
        pass


def _select_images_dir(dept_id: str | None = None):
    dept = str(dept_id or st.session_state.get("active_dept_id") or "ardah").strip() or "ardah"
    if dept == "ardah":
        candidates = (
            Path.cwd() / "saved_accident_images",
            Path(tempfile.gettempdir()) / "bayyinah_images",
        )
    else:
        candidates = (
            _tenant_root(dept) / "saved_accident_images",
            Path(tempfile.gettempdir()) / f"bayyinah_images_{dept}",
        )
    for folder in candidates:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe = folder / ".bayyinah_write_probe"
            probe.write_bytes(b"")
            probe.unlink()
            return folder
        except OSError:
            continue
    return candidates[-1]

SAVED_IMAGES_DIR = _select_images_dir("ardah")
ARABIC_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoKufiArabic-Regular.ttf",
]
GROQ_VISION_MODELS = (
    "meta-llama/llama-4-scout-17b-16e-instruct",
    "meta-llama/llama-4-maverick-17b-128e-instruct",
)

def gregorian_to_hijri_str(gregorian_date):
    year = int(gregorian_date.year)
    month = int(gregorian_date.month)
    day = int(gregorian_date.day)
    if month < 3:
        year -= 1
        month += 12
    century = math.floor(year / 100)
    gregorian_shift = 2 - century + math.floor(century / 4)
    julian_day = math.floor(365.25 * (year + 4716)) + math.floor(30.6001 * (month + 1)) + day + gregorian_shift - 1524
    lunar = julian_day - 1948440 + 10632
    cycles = math.floor((lunar - 1) / 10631)
    lunar = lunar - 10631 * cycles + 354
    jump = (math.floor((10985 - lunar) / 5316) * math.floor((50 * lunar) / 17719)) + (math.floor(lunar / 5670) * math.floor((43 * lunar) / 15238))
    lunar = lunar - (math.floor((30 - jump) / 15) * math.floor((17719 * jump) / 50)) - (math.floor(jump / 16) * math.floor((15238 * jump) / 43)) + 29
    hijri_month = math.floor((24 * lunar) / 709)
    hijri_day = lunar - math.floor((709 * hijri_month) / 24)
    hijri_year = 30 * cycles + jump - 30
    return f"{int(hijri_year):04d}/{int(hijri_month):02d}/{int(hijri_day):02d}"

def get_today_hijri():
    return gregorian_to_hijri_str(datetime.now(KSA_TZ).date())

HIJRI_MONTHS = {
    1: "محرم",
    2: "صفر",
    3: "ربيع الأول",
    4: "ربيع الآخر",
    5: "جمادى الأولى",
    6: "جمادى الآخرة",
    7: "رجب",
    8: "شعبان",
    9: "رمضان",
    10: "شوال",
    11: "ذو القعدة",
    12: "ذو الحجة",
}
HIJRI_YEAR_MIN = 1430
HIJRI_YEAR_MAX = 1455

def hijri_month_day_count(year: int, month: int) -> int:
    try:
        from hijridate import Hijri
        return int(Hijri(int(year), int(month), 1).month_length())
    except Exception:
        return 30

def get_today_hijri_parts() -> tuple[int, int, int]:
    try:
        from hijridate import Gregorian
        today = datetime.now(KSA_TZ).date()
        today_hijri = Gregorian(today.year, today.month, today.day).to_hijri()
        return int(today_hijri.year), int(today_hijri.month), int(today_hijri.day)
    except Exception:
        year, month, day = get_today_hijri().split("/")
        return int(year), int(month), int(day)

def parse_hijri_string(raw: str) -> tuple[int, int, int] | None:
    if not raw:
        return None
    digits_trans = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
    cleaned = raw.strip().translate(digits_trans)
    if re.fullmatch(r"\d{8}", cleaned):
        year, month, day = int(cleaned[:4]), int(cleaned[4:6]), int(cleaned[6:8])
        if HIJRI_YEAR_MIN <= year <= HIJRI_YEAR_MAX and 1 <= month <= 12 and 1 <= day <= hijri_month_day_count(year, month):
            return year, month, day
    parts = [part for part in re.split(r"[/\-\.\s]+", cleaned) if part.isdigit()]
    if len(parts) == 3:
        first, second, third = int(parts[0]), int(parts[1]), int(parts[2])
        if first >= 1400:
            year, month, day = first, second, third
        elif third >= 1400:
            day, month, year = first, second, third
        else:
            return None
        if HIJRI_YEAR_MIN <= year <= HIJRI_YEAR_MAX and 1 <= month <= 12 and 1 <= day <= hijri_month_day_count(year, month):
            return year, month, day
    return None


def parse_ksa_accident_time(raw: str) -> tuple[str, str, str] | None:
    if not raw:
        return None
    digits_trans = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
    text = str(raw).strip().translate(digits_trans)
    text = (
        text.replace("صباحاً", "ص")
        .replace("مساءً", "م")
        .replace("AM", "ص")
        .replace("PM", "م")
        .replace("am", "ص")
        .replace("pm", "م")
    )
    matched = re.fullmatch(r"(\d{1,2}):(\d{2})\s*([صم])?", text)
    if matched:
        hour = int(matched.group(1))
        minute = int(matched.group(2))
        period = matched.group(3)
        if period is None:
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                return None
            period = "م" if hour >= 12 else "ص"
            hour = hour % 12 or 12
        elif not (1 <= hour <= 12 and 0 <= minute <= 59):
            return None
        return f"{hour:02d}", f"{minute:02d}", period
    if re.fullmatch(r"\d{3,4}", text):
        compact = text.zfill(4)
        hour, minute = int(compact[:2]), int(compact[2:])
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            period = "م" if hour >= 12 else "ص"
            hour12 = hour % 12 or 12
            return f"{hour12:02d}", f"{minute:02d}", period
    return None


def render_action_confirm(flag_key: str, message: str, confirm_label: str, confirm_key: str, cancel_key: str) -> bool:
    if not st.session_state.get(flag_key):
        return False
    st.warning(message)
    confirm_col, cancel_col = st.columns(2)
    confirmed = False
    with confirm_col:
        if st.button(confirm_label, key=confirm_key, type="primary", width="stretch"):
            st.session_state.pop(flag_key, None)
            confirmed = True
    with cancel_col:
        if st.button("إلغاء", key=cancel_key, width="stretch"):
            st.session_state.pop(flag_key, None)
            st.rerun()
    return confirmed

@st.cache_data(show_spinner=False)
def _luxury_hijri_css_markup() -> str:
    return """
        <style>
        @media screen {
        html body div:has(> [data-testid="stElementContainer"] #hijri-lux-trigger) [data-testid="stPopover"] > button {
            background: #ffffff !important;
            border: 1px solid #dbe3ee !important;
            border-radius: 10px !important;
            padding: 8px 14px !important;
            box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04) !important;
        }
        html body div:has(> [data-testid="stElementContainer"] #hijri-lux-trigger) [data-testid="stPopover"] > button,
        html body div:has(> [data-testid="stElementContainer"] #hijri-lux-trigger) [data-testid="stPopover"] > button * {
            color: #0f172a !important;
            -webkit-text-fill-color: #0f172a !important;
            font-weight: 700 !important;
            font-size: 14.5px !important;
            opacity: 1 !important;
        }
        html body :is([data-testid="stPopoverBody"], [data-baseweb="popover"]):has(#hijri-lux-scope) {
            background: #ffffff !important;
            border: 1px solid #dbe3ee !important;
            border-radius: 16px !important;
            box-shadow: 0 12px 28px rgba(15, 23, 42, 0.08) !important;
            padding: 12px 14px !important;
            width: 380px !important;
            max-width: 94vw !important;
            direction: rtl !important;
        }
        html body :is([data-testid="stPopoverBody"], [data-baseweb="popover"]):has(#hijri-lux-scope) [data-testid="stVerticalBlock"] {
            gap: 0.42rem !important;
        }
        html body :is([data-testid="stPopoverBody"], [data-baseweb="popover"]):has(#hijri-lux-scope) [data-testid="stHorizontalBlock"] {
            gap: 0.35rem !important;
        }
        html body :is([data-testid="stPopoverBody"], [data-baseweb="popover"]):has(#hijri-lux-scope) .stButton > button:not([kind="primary"]) {
            background: #f8fafc !important;
            border: 1px solid #dbe3ee !important;
            border-radius: 9px !important;
            height: 44px !important;
            min-height: 44px !important;
            padding: 0 4px !important;
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
            box-shadow: none !important;
        }
        html body :is([data-testid="stPopoverBody"], [data-baseweb="popover"]):has(#hijri-lux-scope) .stButton > button:not([kind="primary"]),
        html body :is([data-testid="stPopoverBody"], [data-baseweb="popover"]):has(#hijri-lux-scope) .stButton > button:not([kind="primary"]) * {
            color: #0f172a !important;
            -webkit-text-fill-color: #0f172a !important;
            font-size: 15px !important;
            font-weight: 800 !important;
            line-height: 1 !important;
            white-space: nowrap !important;
            margin: 0 !important;
            padding: 0 !important;
            opacity: 1 !important;
            text-shadow: none !important;
        }
        html body :is([data-testid="stPopoverBody"], [data-baseweb="popover"]):has(#hijri-lux-scope) .stButton > button:not([kind="primary"]):hover {
            background: #e8eef6 !important;
            border-color: #155e95 !important;
            box-shadow: none !important;
        }
        html body :is([data-testid="stPopoverBody"], [data-baseweb="popover"]):has(#hijri-lux-scope) .stButton > button[kind="primary"] {
            background: #155e95 !important;
            border: 1.5px solid #0f4c81 !important;
            border-radius: 9px !important;
            height: 44px !important;
            min-height: 44px !important;
            padding: 0 4px !important;
            box-shadow: none !important;
        }
        html body :is([data-testid="stPopoverBody"], [data-baseweb="popover"]):has(#hijri-lux-scope) .stButton > button[kind="primary"],
        html body :is([data-testid="stPopoverBody"], [data-baseweb="popover"]):has(#hijri-lux-scope) .stButton > button[kind="primary"] * {
            color: #ffffff !important;
            -webkit-text-fill-color: #ffffff !important;
            font-size: 16px !important;
            font-weight: 900 !important;
            line-height: 1 !important;
            white-space: nowrap !important;
            margin: 0 !important;
            padding: 0 !important;
            opacity: 1 !important;
            text-shadow: none !important;
        }
        }
</style>
        """

def inject_luxury_hijri_css():
    st.markdown(_luxury_hijri_css_markup(), unsafe_allow_html=True)

def render_luxury_hijri_picker(state_key: str = "hijri_date", label: str = "تاريخ الحادث (هجري)") -> str:
    inject_luxury_hijri_css()
    today_y, today_m, today_d = get_today_hijri_parts()
    if not HIJRI_YEAR_MIN <= today_y <= HIJRI_YEAR_MAX:
        today_y = 1448
    current_val = str(st.session_state.get(state_key, "") or "").strip()
    parsed = parse_hijri_string(current_val)
    sel_y_key = f"{state_key}_lux_y"
    sel_m_key = f"{state_key}_lux_m"
    sel_d_key = f"{state_key}_lux_d"
    manual_key = f"{state_key}_manual_in"
    # مفاتيح داخلية غير مرتبطة بودجات: آمنة للتعيين قبل الرسم
    if parsed:
        st.session_state[sel_y_key], st.session_state[sel_m_key], st.session_state[sel_d_key] = parsed
    else:
        st.session_state.setdefault(sel_y_key, today_y)
        st.session_state.setdefault(sel_m_key, today_m)
        st.session_state.setdefault(sel_d_key, None)
    # لا تعيّن على مفتاح text_input إن وُجد مسبقاً
    if manual_key not in st.session_state:
        st.session_state[manual_key] = current_val

    def commit_date(year: int, month: int, day: int):
        formatted = f"{int(year):04d}/{int(month):02d}/{int(day):02d}"
        st.session_state[sel_y_key] = int(year)
        st.session_state[sel_m_key] = int(month)
        st.session_state[sel_d_key] = int(day)
        st.session_state[state_key] = formatted
        # علّم للمزامنة قبل إنشاء ودجات الشهر/السنة/الإدخال في الـ rerun التالي
        st.session_state[f"{state_key}_sync_parts"] = True
        st.session_state[f"{state_key}_pending_manual"] = formatted
        st.session_state.hijri_date = formatted
        st.session_state.hijri_manual_date = formatted
        st.session_state.p1_acc_date = formatted
        st.session_state.p1_acc_year = f"{int(year):04d}"
        st.session_state.p1_acc_month = f"{int(month):02d}"
        st.session_state.p1_acc_day = f"{int(day):02d}"

    if parsed:
        picked_year, picked_month, picked_day = parsed
        btn_label = f"📅  {picked_year:04d}/{picked_month:02d}/{picked_day:02d} هـ   •   {picked_day} {HIJRI_MONTHS.get(picked_month, '')}"
    else:
        btn_label = "📅  اختر التاريخ الهجري..."
    safe_label = html.escape(str(label or ""))
    st.markdown(
        f"<div id='hijri-lux-trigger' style='font-size:13.5px; font-weight:600; color:#0f172a; margin-bottom:4px; text-align:right;'>{safe_label}</div>",
        unsafe_allow_html=True,
    )
    with st.popover(btn_label, use_container_width=True):
        st.markdown("<div id='hijri-lux-scope'></div>", unsafe_allow_html=True)
        active_d = st.session_state.get(sel_d_key)
        try:
            active_m = int(st.session_state.get(sel_m_key, today_m))
            active_y = int(st.session_state.get(sel_y_key, today_y))
        except (TypeError, ValueError):
            active_m, active_y = today_m, today_y
        if active_m not in HIJRI_MONTHS:
            active_m = today_m
        preview_txt = (
            f"{active_y:04d}/{active_m:02d}/{int(active_d):02d} هـ"
            if active_d
            else "لم يُحدد اليوم بعد"
        )
        sub_txt = (
            f"{int(active_d)} {HIJRI_MONTHS.get(active_m, '')} {active_y} هـ"
            if active_d
            else f"{HIJRI_MONTHS.get(active_m, '')} {active_y} هـ"
        )
        st.markdown(
            f"""
            <div style="background:#e8eef6; border:1px solid #dbe3ee;
                        border-radius:11px; padding:8px 12px; margin-bottom:4px;
                        display:flex; justify-content:space-between; align-items:center; direction:rtl;">
                <div>
                    <div style="font-size:11px; color:#334155;">التاريخ الهجري المعتمد</div>
                    <div style="font-size:16px; font-weight:800; color:#0f172a;">{preview_txt}</div>
                </div>
                <div style="font-size:12px; font-weight:600; color:#0c4a6e; background:#e0f2fe;
                            padding:4px 9px; border-radius:7px;">
                    {sub_txt}
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        quick_col, clear_col = st.columns([2, 1])
        with quick_col:
            if st.button("⚡ اليوم", key=f"{state_key}_btn_today", use_container_width=True):
                commit_date(today_y, today_m, today_d)
                st.rerun()
        with clear_col:
            if st.button("✖ مسح", key=f"{state_key}_btn_clear", use_container_width=True):
                st.session_state[sel_d_key] = None
                st.session_state[state_key] = ""
                st.session_state[f"{state_key}_pending_manual"] = ""
                st.session_state[f"{state_key}_sync_parts"] = True
                st.session_state.hijri_date = ""
                st.session_state.hijri_manual_date = ""
                st.session_state.p1_acc_date = ""
                st.session_state.p1_acc_day = ""
                st.rerun()
        years_list = list(range(HIJRI_YEAR_MIN, HIJRI_YEAR_MAX + 1))
        if active_y not in years_list:
            active_y = today_y if today_y in years_list else 1448
        month_ui_key = f"{state_key}_sel_month_ui"
        year_ui_key = f"{state_key}_sel_year_ui"
        sync_parts = st.session_state.pop(f"{state_key}_sync_parts", False)
        pending_manual = st.session_state.pop(f"{state_key}_pending_manual", None)
        # قبل إنشاء الودجات فقط: عيّن عند الغياب أو بعد مزامنة صريحة من commit/مسح
        if month_ui_key not in st.session_state:
            st.session_state[month_ui_key] = active_m
        elif sync_parts:
            st.session_state[month_ui_key] = active_m
        if year_ui_key not in st.session_state:
            st.session_state[year_ui_key] = active_y
        elif sync_parts:
            st.session_state[year_ui_key] = active_y
        if pending_manual is not None:
            st.session_state[manual_key] = pending_manual
        elif manual_key not in st.session_state:
            st.session_state[manual_key] = current_val
        month_col, year_col = st.columns([1.25, 1])
        with month_col:
            chosen_m = st.selectbox(
                "الشهر",
                options=list(HIJRI_MONTHS.keys()),
                format_func=lambda month: f"{month:02d} — {HIJRI_MONTHS[month]}",
                key=month_ui_key,
                label_visibility="collapsed",
            )
        with year_col:
            chosen_y = st.selectbox(
                "السنة",
                options=years_list,
                format_func=lambda year: f"{year} هـ",
                key=year_ui_key,
                label_visibility="collapsed",
            )
        if chosen_m != active_m or chosen_y != active_y:
            st.session_state[sel_m_key] = chosen_m
            st.session_state[sel_y_key] = chosen_y
            if st.session_state.get(sel_d_key):
                max_for_month = hijri_month_day_count(chosen_y, chosen_m)
                day_to_keep = min(int(st.session_state[sel_d_key]), max_for_month)
                commit_date(chosen_y, chosen_m, day_to_keep)
                st.rerun()
        max_day = hijri_month_day_count(chosen_y, chosen_m)
        selected_day = st.session_state.get(sel_d_key)
        if selected_day and int(selected_day) > max_day:
            st.session_state[sel_d_key] = max_day
        day_num = 1
        while day_num <= max_day:
            day_cols = st.columns(6)
            for idx in range(6):
                with day_cols[idx]:
                    if day_num <= max_day:
                        is_selected = st.session_state.get(sel_d_key) == day_num
                        if st.button(
                            f"{day_num:02d}",
                            key=f"{state_key}_d_{day_num}",
                            type="primary" if is_selected else "secondary",
                            width="stretch",
                        ):
                            commit_date(chosen_y, chosen_m, day_num)
                            st.rerun()
                        day_num += 1

        def _on_manual_change():
            raw_manual = str(st.session_state.get(manual_key, "") or "").strip()
            parsed_manual = parse_hijri_string(raw_manual)
            error_key = f"{state_key}_manual_error"
            if parsed_manual:
                st.session_state.pop(error_key, None)
                commit_date(*parsed_manual)
            elif raw_manual:
                st.session_state[error_key] = "صيغة التاريخ غير صحيحة. استخدم 1448/06/01"
                st.session_state[manual_key] = current_val

        st.text_input(
            "إدخال رقمي سريع",
            placeholder="كتابة سريعة: 1448/06/01 أو 14480601 ثم Enter",
            key=manual_key,
            on_change=_on_manual_change,
            label_visibility="collapsed",
        )
        hijri_error = st.session_state.pop(f"{state_key}_manual_error", None)
        if hijri_error:
            st.error(str(hijri_error))
    return str(st.session_state.get(state_key, ""))

def get_dept_staff_path(dept_id: str | None = None) -> Path:
    dept = str(dept_id or st.session_state.get("active_dept_id") or "ardah").strip() or "ardah"
    if dept == "ardah":
        return _APP_DIR / ".bayyinah_dept_staff.json"
    return _tenant_root(dept) / ".bayyinah_dept_staff.json"


def get_dept_staff_storage_key(dept_id: str | None = None) -> str:
    dept = str(dept_id or st.session_state.get("active_dept_id") or "ardah").strip() or "ardah"
    return f"bayyinah_dept_staff_{dept}"


DEPT_STAFF_PATH = get_dept_staff_path("ardah")
DEPT_STAFF_STORAGE_KEY = "bayyinah_dept_staff_ardah"
RANKS_LIST = [
    "جندي", "جندي أول", "عريف", "وكيل رقيب", "رقيب", "رقيب أول", "رئيس رقباء",
    "ملازم", "ملازم أول", "نقيب", "رائد", "مقدم", "عقيد", "عميد",
]
ROLE_RANK_DEFAULTS = {
    "officer_1_rank": "عريف",
    "officer_2_rank": "رقيب",
    "manager_rank": "رئيس رقباء",
}
MANUAL_OFFICER_OPTION = "✍️ كتابة / تعديل اسم يدوياً..."


def default_dept_staff_for(dept_id: str | None = None) -> dict:
    dept = str(dept_id or st.session_state.get("active_dept_id") or "ardah").strip() or "ardah"
    cfg = DEPARTMENTS_CONFIG.get(dept) or DEPARTMENTS_CONFIG["ardah"]
    return {
        "dept_region": cfg["default_region"],
        "dept_section": cfg["default_dept"],
        "manager_title": cfg["manager_title"],
        "officer_name": "",
        "officer_rank": "",
        "supervisor_name": "",
        "supervisor_rank": "",
        "officer_report_title": "مباشر الحوادث",
        "supervisor_report_title": "مشرف الحوادث",
        "director_name": "",
        "director_rank": "",
        "manager_report_title": str(cfg.get("manager_report_title") or "مدير شعبة المرور"),
        "show_mubasher": True,
        "show_mushrif": True,
        "show_mudir": True,
        "saved_officers": [],
    }


DEFAULT_DEPT_STAFF = default_dept_staff_for("ardah")
SIDEBAR_FIELD_MAP = (
    ("dept_region", "p1_dept_region"),
    ("dept_section", "p1_dept_branch"),
    ("manager_title", "manager_title"),
    ("officer_name", "officer_1_name"),
    ("officer_rank", "officer_1_rank"),
    ("officer_report_title", "officer_report_title"),
    ("supervisor_name", "officer_2_name"),
    ("supervisor_rank", "officer_2_rank"),
    ("supervisor_report_title", "supervisor_report_title"),
    ("director_name", "manager_name"),
    ("director_rank", "manager_rank"),
    ("manager_report_title", "manager_report_title"),
)
SIDEBAR_SESSION_KEYS = {widget_key for _storage_key, widget_key in SIDEBAR_FIELD_MAP}
SIGNER_SHOW_KEYS = ("show_mubasher", "show_mushrif", "show_mudir")
PARTY_SMART_DEFAULTS = {
    "المشاركة": "سائق",
    "الحالة": "سليم",
    "التأهيل": "مؤهل للقيادة",
}
VEHICLE_SMART_DEFAULTS = {
    "نوع الترخيص": "خصوصي",
    "التأمين": "ساري",
    "ملكية المركبة": "السائق هو المالك",
}

def load_permanent_dept_staff() -> dict:
    dept_id = str(st.session_state.get("active_dept_id") or "ardah").strip() or "ardah"
    cache_key = f"_perm_dept_staff_{dept_id}"
    if cache_key not in st.session_state:
        disk_data = {}
        staff_path = get_dept_staff_path(dept_id)
        if staff_path.exists():
            try:
                disk_data = json.loads(staff_path.read_text(encoding="utf-8"))
            except Exception:
                disk_data = {}
        if not isinstance(disk_data, dict):
            disk_data = {}
        seeded = {**default_dept_staff_for(dept_id), **disk_data}
        if not str(seeded.get("manager_title") or "").strip():
            seeded["manager_title"] = default_dept_staff_for(dept_id)["manager_title"]
        if not str(seeded.get("officer_report_title") or "").strip():
            seeded["officer_report_title"] = "مباشر الحوادث"
        if not str(seeded.get("supervisor_report_title") or "").strip():
            seeded["supervisor_report_title"] = "مشرف الحوادث"
        seeded["manager_report_title"] = _clean_manager_report_title(
            seeded.get("manager_report_title"),
            seeded.get("manager_title"),
        )
        for show_key in ("show_mubasher", "show_mushrif", "show_mudir"):
            if show_key not in seeded:
                seeded[show_key] = True
            else:
                seeded[show_key] = bool(seeded.get(show_key))
        st.session_state[cache_key] = seeded
        st.session_state["_perm_dept_staff"] = seeded
    else:
        st.session_state["_perm_dept_staff"] = st.session_state[cache_key]
    return st.session_state["_perm_dept_staff"]

def save_permanent_dept_staff(data: dict) -> bool:
    dept_id = str(st.session_state.get("active_dept_id") or "ardah").strip() or "ardah"
    st.session_state["_perm_dept_staff"] = dict(data)
    st.session_state[f"_perm_dept_staff_{dept_id}"] = dict(data)
    try:
        staff_path = get_dept_staff_path(dept_id)
        staff_path.parent.mkdir(parents=True, exist_ok=True)
        staff_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return True
    except Exception as error:
        st.error(f"تعذر حفظ الإعدادات الثابتة على القرص: {error}")
        return False

def capture_sidebar_before_reset():
    """يحفظ آخر قيم القائمة قبل مسح الجلسة حتى لا تضيع مع حادث جديد أو مسح الحقول."""
    if not any(widget_key in st.session_state for _storage_key, widget_key in SIDEBAR_FIELD_MAP):
        return
    data = load_permanent_dept_staff()
    for storage_key, widget_key in SIDEBAR_FIELD_MAP:
        if widget_key in st.session_state:
            data[storage_key] = str(st.session_state.get(widget_key) or "")
    for show_key in SIGNER_SHOW_KEYS:
        if show_key in st.session_state:
            data[show_key] = bool(st.session_state.get(show_key))
    save_permanent_dept_staff(data)

def _mirror_dept_staff_local_storage(data: dict):
    payload = json.dumps(data, ensure_ascii=False)
    storage_key = get_dept_staff_storage_key()
    components.html(
        "<script>(function(){try{var w=window.parent;if(w&&w.localStorage){w.localStorage.setItem(%s,%s);}}catch(e){}})();</script>"
        % (json.dumps(storage_key), json.dumps(payload)),
        height=0,
        width=0,
    )

def _clean_saved_officers(presets) -> list:
    cleaned = []
    seen = set()
    for item in presets or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        rank = str(item.get("rank") or "").strip()
        if rank not in RANKS_LIST:
            rank = ""
        label = f"{rank} / {name}" if rank else name
        if label in seen:
            continue
        seen.add(label)
        cleaned.append({"name": name, "rank": rank, "label": label})
    return cleaned

def _ensure_role_rank(rank_key: str) -> str:
    default_rank = ROLE_RANK_DEFAULTS[rank_key]
    current = st.session_state.get(rank_key)
    if current is None or str(current).strip() not in RANKS_LIST:
        st.session_state[rank_key] = default_rank
    return default_rank

def _clean_report_title(value, default: str) -> str:
    text = str(value or "").strip()
    text = text.rstrip("/").strip()
    return text or default


def _clean_manager_report_title(value, manager_title=None) -> str:
    """مسمى مدير القسم داخل البطاقة، بلا شرطة مائلة زائدة في الافتراضي."""
    fallback = str(manager_title or "").replace("/", " ")
    fallback = re.sub(r"\s+", " ", fallback).strip() or "مدير شعبة المرور"
    text = str(value or "").strip()
    if not text:
        text = fallback
    text = text.replace("/", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text or "مدير شعبة المرور"


def _signer_visible(show_key: str) -> bool:
    value = st.session_state.get(show_key, True)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in {"", "0", "false", "no", "off"}


def render_signatory_card(
    card_key: str,
    title: str,
    name_key: str,
    rank_key: str,
    presets,
    on_commit,
    report_title_key: str | None = None,
    report_title_default: str = "",
    show_key: str | None = None,
):
    """بطاقة صفة واحدة: قائمة اسم محفوظة، والكتابة اليدوية تظهر عند طلبها فقط."""
    default_rank = _ensure_role_rank(rank_key)
    if name_key not in st.session_state or st.session_state.get(name_key) is None:
        st.session_state[name_key] = ""
    if show_key and show_key not in st.session_state:
        st.session_state[show_key] = True
    if report_title_key:
        current_title = _clean_report_title(
            st.session_state.get(report_title_key),
            report_title_default,
        )
        if str(st.session_state.get(report_title_key) or "") != current_title:
            st.session_state[report_title_key] = current_title
    saved = _clean_saved_officers(presets)
    options = [item["label"] for item in saved] + [MANUAL_OFFICER_OPTION]
    pick_key = f"{name_key}_source"
    current_name = str(st.session_state.get(name_key) or "").strip()
    current_rank = str(st.session_state.get(rank_key) or "").strip()
    if pick_key not in st.session_state or st.session_state.get(pick_key) not in options:
        match = ""
        for item in saved:
            if item["name"] != current_name:
                continue
            match = item["label"]
            if item["rank"] == current_rank:
                break
        st.session_state[pick_key] = match or MANUAL_OFFICER_OPTION

    def _on_pick():
        picked = st.session_state.get(pick_key)
        for item in saved:
            if item["label"] != picked:
                continue
            st.session_state[name_key] = item["name"]
            st.session_state[rank_key] = item["rank"] if item["rank"] in RANKS_LIST else default_rank
            break
        on_commit()

    role_label = re.sub(r"^[0-9]+️⃣\s*", "", str(title or "")).strip() or "المعدّ"
    with st.container(key=card_key):
        st.markdown(
            f'<div class="officer-role-card"><div class="officer-role-title">{html.escape(title)}</div></div>',
            unsafe_allow_html=True,
        )
        if show_key:
            if show_key in st.session_state:
                st.checkbox(f"إظهار {role_label} في التقرير", key=show_key)
            else:
                st.checkbox(f"إظهار {role_label} في التقرير", value=True, key=show_key)
        if saved:
            picked_label = st.selectbox(f"اسم {role_label}", options=options, key=pick_key, on_change=_on_pick)
        else:
            picked_label = MANUAL_OFFICER_OPTION
        if picked_label != MANUAL_OFFICER_OPTION:
            for item in saved:
                if item["label"] == picked_label and st.session_state.get(name_key) != item["name"]:
                    st.session_state[name_key] = item["name"]
                    break
        else:
            st.text_input(
                f"كتابة اسم {role_label}",
                key=name_key,
                on_change=on_commit,
                placeholder="اكتب الاسم المعتمد",
            )
        if report_title_key:
            st.text_input(
                "المسمى في التقرير",
                key=report_title_key,
                on_change=on_commit,
            )
        st.selectbox(f"رتبة {role_label}", options=list(RANKS_LIST), key=rank_key, on_change=on_commit)

def render_persistent_sidebar_settings():
    """إعدادات القسم والمنسوبين: ملف محلي + localStorage، ولا يمسحها حادث جديد."""
    data = load_permanent_dept_staff()
    force = bool(st.session_state.pop("_restore_perm_sidebar", False))
    staff_path = get_dept_staff_path()
    file_exists = staff_path.exists()
    seed_flag = f"_perm_sidebar_seeded_{st.session_state.get('active_dept_id') or 'ardah'}"
    if force and file_exists:
        for storage_key, widget_key in SIDEBAR_FIELD_MAP:
            st.session_state[widget_key] = str(data.get(storage_key, "") or "")
        for show_key in SIGNER_SHOW_KEYS:
            st.session_state[show_key] = bool(data.get(show_key, True))
        st.session_state[seed_flag] = True
        st.session_state["_perm_sidebar_seeded"] = True
    elif not st.session_state.get(seed_flag):
        for storage_key, widget_key in SIDEBAR_FIELD_MAP:
            stored = str(data.get(storage_key, "") or "")
            current = str(st.session_state.get(widget_key) or "").strip()
            if file_exists or not current:
                st.session_state[widget_key] = stored
        for show_key in SIGNER_SHOW_KEYS:
            if show_key not in st.session_state:
                st.session_state[show_key] = bool(data.get(show_key, True))
        st.session_state[seed_flag] = True
        st.session_state["_perm_sidebar_seeded"] = True
    def _commit_sidebar_settings():
        current = load_permanent_dept_staff()
        for storage_key, widget_key in SIDEBAR_FIELD_MAP:
            current[storage_key] = str(st.session_state.get(widget_key, "") or "")
        for show_key in SIGNER_SHOW_KEYS:
            current[show_key] = bool(st.session_state.get(show_key, True))
        presets = [item for item in list(current.get("saved_officers") or []) if isinstance(item, dict)]
        for name_field, rank_field in (
            ("officer_name", "officer_rank"),
            ("supervisor_name", "supervisor_rank"),
            ("director_name", "director_rank"),
        ):
            name = str(current.get(name_field) or "").strip()
            rank = str(current.get(rank_field) or "").strip()
            if name and not any(item.get("name") == name and item.get("rank") == rank for item in presets):
                presets.append({"name": name, "rank": rank})
        current["saved_officers"] = presets
        if save_permanent_dept_staff(current):
            _mirror_dept_staff_local_storage(current)
            st.toast("تم حفظ الإعدادات الثابتة", icon="💾")
            st.session_state["_sidebar_save_ok"] = True

    def _noop_commit():
        return None

    manager_title_default = str(
        data.get("manager_title")
        or default_dept_staff_for().get("manager_title")
        or "مدير القسم / الشعبة"
    )
    if "manager_title" not in st.session_state or not str(st.session_state.get("manager_title") or "").strip():
        st.session_state["manager_title"] = manager_title_default

    with st.container(key="glow-dept"):
        st.header("⚙️ الإعدادات الثابتة للقسم")
        dept_region = st.text_input("إدارة مرور منطقة", key="p1_dept_region")
        dept_branch = st.text_input("القسم / الشعبة", key="p1_dept_branch")
    with st.container(key="glow-officers"):
        st.subheader("👮‍♂️ بيانات معدي التقرير المعتمدين")
        presets = data.get("saved_officers") or []
        for rank_key in ROLE_RANK_DEFAULTS:
            _ensure_role_rank(rank_key)
        if "officer_report_title" not in st.session_state or not str(st.session_state.get("officer_report_title") or "").strip():
            st.session_state["officer_report_title"] = str(
                data.get("officer_report_title") or "مباشر الحوادث"
            ).strip() or "مباشر الحوادث"
        if "supervisor_report_title" not in st.session_state or not str(st.session_state.get("supervisor_report_title") or "").strip():
            st.session_state["supervisor_report_title"] = str(
                data.get("supervisor_report_title") or "مشرف الحوادث"
            ).strip() or "مشرف الحوادث"
        current_manager_title = str(st.session_state.get("manager_report_title") or "").strip()
        if (not current_manager_title) or ("/" in current_manager_title):
            manager_title_inside = _clean_manager_report_title(
                current_manager_title or data.get("manager_report_title"),
                st.session_state.get("manager_title") or data.get("manager_title"),
            )
            st.session_state["manager_report_title"] = manager_title_inside
        else:
            manager_title_inside = current_manager_title
        for show_key in SIGNER_SHOW_KEYS:
            if show_key not in st.session_state:
                st.session_state[show_key] = bool(data.get(show_key, True))
        render_signatory_card(
            "officer_role_mubasher",
            "1️⃣ مباشر الحوادث",
            "officer_1_name",
            "officer_1_rank",
            presets,
            _noop_commit,
            report_title_key="officer_report_title",
            report_title_default="مباشر الحوادث",
            show_key="show_mubasher",
        )
        render_signatory_card(
            "officer_role_supervisor",
            "2️⃣ مشرف الحوادث",
            "officer_2_name",
            "officer_2_rank",
            presets,
            _noop_commit,
            report_title_key="supervisor_report_title",
            report_title_default="مشرف الحوادث",
            show_key="show_mushrif",
        )
        render_signatory_card(
            "officer_role_manager",
            "3️⃣ مدير القسم",
            "manager_name",
            "manager_rank",
            presets,
            _noop_commit,
            report_title_key="manager_report_title",
            report_title_default=manager_title_inside,
            show_key="show_mudir",
        )
        render_signature_setup_panel()
        officer_1_name = str(st.session_state.get("officer_1_name") or "")
        officer_1_rank = str(st.session_state.get("officer_1_rank") or "")
        officer_2_name = str(st.session_state.get("officer_2_name") or "")
        officer_2_rank = str(st.session_state.get("officer_2_rank") or "")
        manager_name = str(st.session_state.get("manager_name") or "")
        manager_rank = str(st.session_state.get("manager_rank") or "")
    if st.button("💾 حفظ الإعدادات الثابتة", key="_sidebar_save_perm_settings", use_container_width=True):
        _commit_sidebar_settings()
    if st.session_state.pop("_sidebar_save_ok", False):
        st.success("تم حفظ إعدادات القسم والمنسوبين بنجاح.")
    return (
        dept_region,
        dept_branch,
        officer_1_name,
        officer_1_rank,
        officer_2_name,
        officer_2_rank,
        manager_name,
        manager_rank,
    )

def render_smart_time_picker(state_key: str = "p1_acc_time", label: str = "الوقت") -> str:
    current_val = str(st.session_state.get(state_key, "") or "").strip()
    hour_key = f"{state_key}_h"
    minute_key = f"{state_key}_m"
    period_key = f"{state_key}_p"
    seed_key = f"{state_key}_seeded"
    parsed_time = parse_ksa_accident_time(current_val)
    if parsed_time and st.session_state.get(seed_key) != current_val:
        st.session_state[hour_key], st.session_state[minute_key], st.session_state[period_key] = parsed_time
        st.session_state[seed_key] = current_val
    elif not parsed_time:
        st.session_state.setdefault(hour_key, "01")
        st.session_state.setdefault(minute_key, "00")
        st.session_state.setdefault(period_key, "ص")

    def set_ksa_now():
        now_ksa = datetime.now(KSA_TZ)
        hr_24 = now_ksa.hour
        period = "م" if hr_24 >= 12 else "ص"
        hr_12 = hr_24 % 12 or 12
        formatted = f"{hr_12:02d}:{now_ksa.minute:02d} {period}"
        st.session_state[state_key] = formatted
        st.session_state[f"{state_key}_manual"] = formatted
        st.session_state[seed_key] = formatted

    btn_text = f"🕒  {current_val}" if current_val else "🕒  حدد وقت الحادث..."
    safe_label = html.escape(str(label or ""))
    st.markdown(
        f"<div id='hijri-lux-trigger' style='font-size:13.5px; font-weight:600; color:#0f172a; margin-bottom:4px; text-align:right;'>{safe_label}</div>",
        unsafe_allow_html=True,
    )
    with st.popover(btn_text, width="stretch"):
        st.markdown("<div id='hijri-lux-scope'></div>", unsafe_allow_html=True)
        t_c1, t_c2 = st.columns([2.2, 1])
        with t_c1:
            if st.button("⚡ وقت الآن (توقيت المملكة)", key=f"{state_key}_now_btn", width="stretch"):
                set_ksa_now()
                st.rerun()
        with t_c2:
            if st.button("✖ مسح", key=f"{state_key}_clr_btn", width="stretch"):
                st.session_state[state_key] = ""
                st.session_state[f"{state_key}_manual"] = ""
                st.session_state.pop(seed_key, None)
                st.rerun()
        hc1, hc2, hc3 = st.columns([1, 1, 1])
        with hc1:
            sel_h = st.selectbox("الساعة", [f"{h:02d}" for h in range(1, 13)], key=hour_key)
        with hc2:
            sel_m = st.selectbox("الدقيقة", [f"{m:02d}" for m in range(0, 60)], key=minute_key)
        with hc3:
            sel_p = st.selectbox("الفترة", ["ص", "م"], key=period_key)
        if st.button("✓ اعتماد الوقت المحدد", key=f"{state_key}_apply_btn", type="primary", width="stretch"):
            chosen_time = f"{sel_h}:{sel_m} {sel_p}"
            st.session_state[state_key] = chosen_time
            st.session_state[f"{state_key}_manual"] = chosen_time
            st.session_state[seed_key] = chosen_time
            st.rerun()

        def _on_manual_time():
            raw = str(st.session_state.get(f"{state_key}_manual", "")).strip()
            parsed_manual = parse_ksa_accident_time(raw)
            error_key = f"{state_key}_manual_error"
            if parsed_manual:
                formatted = f"{parsed_manual[0]}:{parsed_manual[1]} {parsed_manual[2]}"
                st.session_state[state_key] = formatted
                st.session_state[f"{state_key}_manual"] = formatted
                st.session_state[seed_key] = formatted
                st.session_state.pop(error_key, None)
            elif raw:
                st.session_state[error_key] = "صيغة الوقت غير صحيحة. استخدم 04:30 م أو 1630"
                st.session_state[f"{state_key}_manual"] = current_val

        manual_key = f"{state_key}_manual"
        if manual_key not in st.session_state:
            st.session_state[manual_key] = current_val
        st.text_input(
            "كتابة سريعة للوقت",
            placeholder="كتابة سريعة مثل: 04:30 م أو 1630 ثم Enter",
            key=manual_key,
            on_change=_on_manual_time,
        )
        time_error = st.session_state.pop(f"{state_key}_manual_error", None)
        if time_error:
            st.error(str(time_error))
    return str(st.session_state.get(state_key, ""))

def fill_smart_table_defaults(df, defaults_map: dict):
    """استبدال القيم الفارغة أو None بالخيار الافتراضي القياسي لكل عمود."""
    if df is None or df.empty:
        return df
    df_clean = df.copy()
    for col_name, default_val in defaults_map.items():
        if col_name not in df_clean.columns:
            df_clean[col_name] = default_val
        else:
            df_clean[col_name] = df_clean[col_name].apply(
                lambda v: default_val if (v is None or str(v).strip() == "" or str(v).strip().lower() in ("none", "nan")) else v
            )
    return df_clean

def _official_article_cite(code: str) -> str:
    """يحذف اللاحقة المختصرة داخل القوس مثل «- إشارة» ويبقي رقم المادة النظامي."""
    return re.sub(r"\s*-\s*[^)]+", "", str(code or "").strip())


def _ensure_selected_article_parties(selected_ids=None) -> dict:
    """خريطة طرف لكل مادة مختارة: p1 / p2 / both."""
    ids = list(selected_ids if selected_ids is not None else (st.session_state.get("selected_articles") or []))
    raw = st.session_state.get("selected_article_parties")
    if not isinstance(raw, dict):
        raw = {}
    cleaned = {}
    for aid in ids:
        val = str(raw.get(aid) or "both").strip().lower()
        if val not in {"p1", "p2", "both"}:
            val = "both"
        cleaned[aid] = val
    st.session_state.selected_article_parties = cleaned
    return cleaned


def _party_label_ar(code: str) -> str:
    return {"p1": "الطرف الأول", "p2": "الطرف الثاني", "both": "مشترك"}.get(str(code or "both"), "مشترك")


def _normalize_liability_seen_key(text: str) -> str:
    """تطبيع نص بند للإدانة لمقارنة التكرار (strip + توحيد المسافات)."""
    return re.sub(r"\s+", " ", str(text or "").strip())


def _liability_fingerprint(text: str) -> str:
    """بصمة تكرار: النص الكامل أو (الإسناد + متن النص الرسمي)."""
    ln = _normalize_liability_seen_key(text)
    if not ln:
        return ""
    m = re.match(r"^(.*?)،\s*والتي تنص على:\s*\(\s*(.*?)\s*\)\.?\s*$", ln, flags=re.S)
    if m:
        cite = _normalize_liability_seen_key(m.group(1))
        body = _normalize_liability_seen_key(m.group(2))
        return f"{cite}||{body}"
    return ln


def _dedupe_liability_lines(lines, *, article_ids=None) -> list[str]:
    """امنع تكرار البنود عبر تتبع المعرفات والنصوص المطبوعة بعد التطبيع."""
    out: list[str] = []
    seen: set[str] = set()
    aliases = globals().get("_TRAFFIC_ARTICLE_ID_ALIASES") or {}
    for raw_id in list(article_ids or []):
        aid = str(aliases.get(str(raw_id or "").strip(), str(raw_id or "").strip()) or "").strip()
        if aid:
            seen.add(f"id:{aid}")
            seen.add(f"id:{raw_id}")
    for raw in list(lines or []):
        ln = str(raw or "").strip()
        if not ln or "|" in ln:
            continue
        fp = _liability_fingerprint(ln)
        if not fp or fp in seen:
            continue
        seen.add(fp)
        norm = _normalize_liability_seen_key(ln)
        if norm:
            seen.add(norm)
        out.append(ln)
    return out


def sync_party_conviction_lines_from_selection(selected_ids=None) -> None:
    """اربط المواد المختارة مباشرة بأسباب الإدانة حسب طرف كل مادة."""
    raw_ids = list(selected_ids if selected_ids is not None else (st.session_state.get("selected_articles") or []))
    try:
        ids = list(expand_article_ids(raw_ids))
    except Exception:
        ids = list(raw_ids)
    # حافظ على طرف المادة القديمة المدمجة لأبنائها
    base_parties = _ensure_selected_article_parties(raw_ids)
    parties = dict(base_parties)
    expand_map = globals().get("LEGACY_COMBINED_ARTICLE_EXPAND") or {}
    for raw, group in expand_map.items():
        if raw in base_parties:
            for gid in group:
                parties.setdefault(gid, base_parties.get(raw, "both"))
    parties = {k: v for k, v in parties.items() if k in set(ids) or k in set(raw_ids)}
    art_map = globals().get("TRAFFIC_LAW_BY_ID") or {}
    aliases = globals().get("_TRAFFIC_ARTICLE_ID_ALIASES") or {}

    def _lines_for(side: str) -> list[str]:
        out = []
        seen_ids: set[str] = set()
        seen_text: set[str] = set()
        for raw in ids:
            aid = aliases.get(raw, raw)
            if not aid or aid in seen_ids:
                continue
            seen_ids.add(aid)
            side_code = parties.get(raw) or parties.get(aid) or "both"
            if side == "p1" and side_code not in {"p1", "both"}:
                continue
            if side == "p2" and side_code not in {"p2", "both"}:
                continue
            art = art_map.get(aid) if isinstance(art_map, dict) else None
            if not isinstance(art, dict):
                continue
            line = _literal_statute_line_for_article(art)
            if not line:
                continue
            try:
                parts = list(split_pipe_conviction_text(line))
            except Exception:
                parts = [line]
            for part in parts:
                part = str(part or "").strip()
                if not part or "|" in part:
                    continue
                fp = _liability_fingerprint(part)
                if not fp or fp in seen_text:
                    continue
                seen_text.add(fp)
                seen_text.add(_normalize_liability_seen_key(part))
                out.append(part)
        return out

    # لا تستبدل نصاً يدوياً بالكامل إن وُجدت أسطر غير نظامية؛ احرص على بنود المواد المختارة
    # saved_articles_p1 / saved_articles_p2 = قوائم بنود أسباب كل طرف بعد إزالة التكرار
    for field_id, side in (("p1_reasons", "p1"), ("p2_reasons", "p2")):
        wanted = _lines_for(side)
        try:
            current = _read_tab3_saved_text(field_id)
        except Exception:
            current = str(st.session_state.get(field_id) or "")
        current_lines = [ln.strip() for ln in str(current or "").splitlines() if ln.strip()]
        # أزل بنود الإدانة القديمة المعروفة لأي مادة ثم أعد المطلوب لهذا الطرف
        known = set()
        known_fp = set()
        for raw in list(art_map.keys()) if isinstance(art_map, dict) else []:
            art = art_map.get(raw)
            if isinstance(art, dict):
                ln = _literal_statute_line_for_article(art)
                if ln:
                    known.add(ln)
                    known.add(_normalize_liability_seen_key(ln))
                    known_fp.add(_liability_fingerprint(ln))
                    try:
                        for part in split_pipe_conviction_text(ln):
                            known.add(part)
                            known.add(_normalize_liability_seen_key(part))
                            known_fp.add(_liability_fingerprint(part))
                    except Exception:
                        pass
        kept_manual = []
        for ln in current_lines:
            n = _normalize_liability_seen_key(ln)
            fp = _liability_fingerprint(ln)
            if ln in known or n in known or (fp and fp in known_fp):
                continue
            kept_manual.append(ln)
        merged = _dedupe_liability_lines(list(kept_manual) + list(wanted), article_ids=ids)
        # خزّن أيضاً كقائمة مواد محفوظة لكل طرف لمنع التكرار لاحقاً
        st.session_state[f"saved_articles_{side}"] = list(merged)
        joined = "\n".join(merged)
        if joined != str(current or "").strip():
            try:
                manual = _tab3_text_is_manual(field_id)
            except Exception:
                manual = False
            try:
                _write_tab3_saved_text(field_id, joined, mark_manual=manual)
            except Exception:
                st.session_state[field_id] = joined
    st.session_state.pop("liability_html", None)
    st.session_state.pop(SAVED_OPINION_TEXT, None)


def render_traffic_law_engine_ui():
    """واجهة محرك المواد: أقسام أفقية + اختيار تراكمي + طرف + إزالة."""
    st.subheader("📚 محرك المواد النظامية وفروعها")

    if not isinstance(st.session_state.get("selected_articles"), list):
        stored = list(get_form_value("selected_articles") or [])
    else:
        stored = list(st.session_state.get("selected_articles") or [])
    migrated = []
    for article_id in stored:
        article_id = _TRAFFIC_ARTICLE_ID_ALIASES.get(article_id, article_id)
        if article_id in TRAFFIC_LAW_BY_ID and article_id not in migrated:
            migrated.append(article_id)
    st.session_state.selected_articles = migrated
    _ensure_selected_article_parties(migrated)

    section_labels = [row["label"] for row in LAW_UI_SECTIONS]
    label_to_id = {row["label"]: row["id"] for row in LAW_UI_SECTIONS}
    if "law_ui_section_label" not in st.session_state:
        st.session_state.law_ui_section_label = section_labels[0]
    if st.session_state.law_ui_section_label not in label_to_id:
        st.session_state.law_ui_section_label = section_labels[0]

    chosen_label = st.radio(
        "أقسام المواد النظامية",
        options=section_labels,
        horizontal=True,
        key="law_ui_section_label",
        label_visibility="collapsed",
    )
    section_id = label_to_id.get(chosen_label, "search")

    search_q = ""
    if section_id == "search":
        search_q = st.text_input(
            "ابحث في المواد والجداول (تقاطع، فرعي، قف، دوار، إشارة…)",
            key="law_ui_search_query",
            placeholder="مثال: أفضلية / قف / جدول 4 / فرعي",
        )
    else:
        search_q = st.text_input(
            "تصفية داخل القسم الحالي",
            key=f"law_ui_filter_{section_id}",
            placeholder="اكتب للتصفية داخل هذا القسم",
        )

    section_articles = articles_for_ui_section(section_id, query=search_q)
    section_ids = [a["id"] for a in section_articles if a.get("id") in TRAFFIC_LAW_BY_ID]
    widget_key = f"law_section_multiselect_{section_id}"

    # مزامنة قيمة ويدجت القسم مع الاختيار التراكمي دون فقدان الأقسام الأخرى
    desired_widget = [aid for aid in st.session_state.selected_articles if aid in section_ids]
    if widget_key not in st.session_state:
        st.session_state[widget_key] = desired_widget
    else:
        # حدّث إن تغيّر المصدر التراكمي (إزالة من الأسفل مثلاً)
        cur_widget = list(st.session_state.get(widget_key) or [])
        if set(cur_widget) != set(desired_widget) and st.session_state.get("_law_force_section_sync") == section_id:
            st.session_state[widget_key] = desired_widget
            st.session_state.pop("_law_force_section_sync", None)
        elif any(x not in section_ids for x in cur_widget):
            st.session_state[widget_key] = [x for x in cur_widget if x in section_ids]

    picked = st.multiselect(
        f"مواد القسم: {chosen_label}",
        options=section_ids,
        format_func=lambda article_id: TRAFFIC_LAW_BY_ID.get(article_id, {}).get("label", article_id),
        key=widget_key,
    )

    master = list(st.session_state.get("selected_articles") or [])
    section_set = set(section_ids)
    picked_set = set(picked)
    master = [aid for aid in master if aid not in section_set or aid in picked_set]
    for aid in picked:
        if aid not in master:
            master.append(aid)
    st.session_state.selected_articles = master
    parties = _ensure_selected_article_parties(master)

    st.markdown("### ✅ المواد النظامية المختارة على الحادث")
    if not master:
        st.caption("لا توجد مواد مختارة بعد. اختر من القسم أعلاه؛ الاختيار تراكمي بين الأقسام.")
    else:
        for aid in master:
            art = TRAFFIC_LAW_BY_ID.get(aid) or {}
            full_line = _literal_statute_line_for_article(art) if isinstance(art, dict) else ""
            if not full_line:
                full_line = str(art.get("compactConviction") or art.get("label") or aid)
            c_txt, c_party, c_del = st.columns([6.2, 2.3, 0.8])
            with c_txt:
                st.markdown(f"**{art.get('label') or aid}**")
                st.caption(full_line)
            with c_party:
                party_opts = ["الطرف الأول", "الطرف الثاني", "مشترك"]
                inv = {"p1": "الطرف الأول", "p2": "الطرف الثاني", "both": "مشترك"}
                cur = inv.get(parties.get(aid, "both"), "مشترك")
                new_label = st.selectbox(
                    "الطرف",
                    options=party_opts,
                    index=party_opts.index(cur) if cur in party_opts else 2,
                    key=f"law_party_select_{aid}",
                    label_visibility="collapsed",
                )
                parties[aid] = {"الطرف الأول": "p1", "الطرف الثاني": "p2", "مشترك": "both"}[new_label]
            with c_del:
                if st.button("✖", key=f"law_remove_{aid}", help="إزالة المادة", use_container_width=True):
                    st.session_state.selected_articles = [x for x in master if x != aid]
                    st.session_state.selected_article_parties = {
                        k: v for k, v in parties.items() if k != aid
                    }
                    st.session_state["_law_force_section_sync"] = section_id
                    # نظّف ويدجت القسم الحالي
                    if widget_key in st.session_state:
                        st.session_state[widget_key] = [
                            x for x in list(st.session_state.get(widget_key) or []) if x != aid
                        ]
                    st.rerun()
        st.session_state.selected_article_parties = parties

    selected_law_ids = list(st.session_state.get("selected_articles") or [])
    sync_liability_reasons_to_selected_articles(selected_law_ids)
    try:
        sync_party_conviction_lines_from_selection(selected_law_ids)
    except Exception:
        pass
    render_legal_articles_inserter(
        [TRAFFIC_LAW_BY_ID[article_id] for article_id in selected_law_ids if article_id in TRAFFIC_LAW_BY_ID],
        p1_reasons_key="p1_reasons",
        p2_reasons_key="p2_reasons",
    )
    return selected_law_ids


def render_legal_articles_inserter(selected_articles: list, p1_reasons_key: str = "p1_reasons", p2_reasons_key: str = "p2_reasons"):
    """إدراج النص النظامي الحرفي للمواد المختارة في أسباب الطرف الأول أو الثاني."""
    if not selected_articles:
        return

    def _normalize_article_obj(item):
        if isinstance(item, dict):
            return item
        # تسامح مع تمرير id أو code بالخطأ
        art_map = globals().get("TRAFFIC_LAW_BY_ID") or {}
        key = str(item or "").strip()
        if key in art_map:
            return art_map[key]
        for art in art_map.values():
            if isinstance(art, dict) and str(art.get("code") or "").strip() == key:
                return art
            if isinstance(art, dict) and str(art.get("id") or "").strip() == key:
                return art
        return None

    def _append_articles(target_key: str):
        if target_key in TAB3_LOCKED_TEXT_BY_ID:
            existing = _read_tab3_saved_text(target_key)
        else:
            existing = str(st.session_state.get(target_key, "") or "").strip()
        existing_lines = [ln.strip() for ln in existing.splitlines() if ln.strip()]
        try:
            expanded = list(expand_article_ids(selected_articles))
        except Exception:
            expanded = list(selected_articles or [])
        seen_ids: set[str] = set()
        for raw in expanded:
            art = _normalize_article_obj(raw)
            if not isinstance(art, dict):
                continue
            aid = str(art.get("id") or "").strip()
            if aid and aid in seen_ids:
                continue
            if aid:
                seen_ids.add(aid)
            line = _literal_statute_line_for_article(art)
            if not line:
                continue
            try:
                parts = list(split_pipe_conviction_text(line))
            except Exception:
                parts = [line]
            for part in parts:
                part = str(part or "").strip()
                if part and "|" not in part:
                    existing_lines.append(part)
        existing_lines = _dedupe_liability_lines(existing_lines, article_ids=list(seen_ids))
        joined = "\n".join(existing_lines)
        if target_key in TAB3_LOCKED_TEXT_BY_ID:
            _write_tab3_saved_text(target_key, joined, mark_manual=True)
            _bump_tab3_text_rev(target_key)
        else:
            st.session_state[target_key] = joined

    ins_c1, ins_c2 = st.columns(2)
    with ins_c1:
        if st.button("➕ إدراج المواد المختارة في أسباب إدانة الطرف الأول", key="btn_ins_art_p1", use_container_width=True):
            _append_articles(p1_reasons_key)
            try:
                apply_full_accident_narrative(force=True)
            except Exception:
                st.session_state["_pending_full_narrative_force"] = True
            st.rerun()
    with ins_c2:
        if st.button("➕ إدراج المواد المختارة في أسباب إدانة الطرف الثاني", key="btn_ins_art_p2", use_container_width=True):
            _append_articles(p2_reasons_key)
            try:
                apply_full_accident_narrative(force=True)
            except Exception:
                st.session_state["_pending_full_narrative_force"] = True
            st.rerun()

SAVED_PROCEDURES_TEXT = "saved_procedures_text"
PROCEDURES_IS_MANUAL = "procedures_is_manual"
PROCEDURES_REV = "procedures_rev"
PROC_TA_VER = "proc_ta_ver"
PREV_SELECTED_PROCS = "prev_selected_procs"
# مفاتيح واجهة المستخدم المطلوبة لآلية القفل الثابتة
ACTIONS_FINAL_TEXT = "actions_final_text"
ACTIONS_TEXTAREA_WIDGET = "actions_textarea_widget"
ACTIONS_MANUAL_LOCKED = "actions_manual_locked"
PREV_ACTIONS_SELECTION = "_prev_actions_selection"
PROCEDURES_PERSIST_KEYS = (
    SAVED_PROCEDURES_TEXT,
    PROCEDURES_IS_MANUAL,
    PROCEDURES_REV,
    PROC_TA_VER,
    PREV_SELECTED_PROCS,
    ACTIONS_FINAL_TEXT,
    ACTIONS_MANUAL_LOCKED,
    PREV_ACTIONS_SELECTION,
)


def _ensure_procedures_defaults() -> None:
    st.session_state.setdefault(SAVED_PROCEDURES_TEXT, "")
    st.session_state.setdefault(PROCEDURES_IS_MANUAL, False)
    st.session_state.setdefault(PROCEDURES_REV, 0)
    st.session_state.setdefault(PROC_TA_VER, int(st.session_state.get(PROCEDURES_REV) or 0))
    st.session_state.setdefault(PREV_SELECTED_PROCS, [])
    st.session_state.setdefault(ACTIONS_FINAL_TEXT, "")
    st.session_state.setdefault(ACTIONS_MANUAL_LOCKED, False)
    st.session_state.setdefault(PREV_ACTIONS_SELECTION, [])
    # ترحيل النص القديم من actions_taken_editor إن وُجد
    if _is_blank_form_value(st.session_state.get(SAVED_PROCEDURES_TEXT)):
        legacy = st.session_state.get("actions_taken_editor")
        if not _is_blank_form_value(legacy):
            st.session_state[SAVED_PROCEDURES_TEXT] = str(legacy)
    # مواءمة الأسماء الجديدة ↔ القديمة
    if _is_blank_form_value(st.session_state.get(ACTIONS_FINAL_TEXT)) and not _is_blank_form_value(
        st.session_state.get(SAVED_PROCEDURES_TEXT)
    ):
        st.session_state[ACTIONS_FINAL_TEXT] = str(st.session_state.get(SAVED_PROCEDURES_TEXT) or "")
    elif not _is_blank_form_value(st.session_state.get(ACTIONS_FINAL_TEXT)) and _is_blank_form_value(
        st.session_state.get(SAVED_PROCEDURES_TEXT)
    ):
        st.session_state[SAVED_PROCEDURES_TEXT] = str(st.session_state.get(ACTIONS_FINAL_TEXT) or "")
    # قفل يدوي موحّد
    locked = bool(st.session_state.get(ACTIONS_MANUAL_LOCKED)) or bool(
        st.session_state.get(PROCEDURES_IS_MANUAL)
    )
    st.session_state[ACTIONS_MANUAL_LOCKED] = locked
    st.session_state[PROCEDURES_IS_MANUAL] = locked
    # بصمة الاختيارات
    if not isinstance(st.session_state.get(PREV_SELECTED_PROCS), list):
        st.session_state[PREV_SELECTED_PROCS] = []
    if not isinstance(st.session_state.get(PREV_ACTIONS_SELECTION), list):
        st.session_state[PREV_ACTIONS_SELECTION] = list(st.session_state.get(PREV_SELECTED_PROCS) or [])
    # لا نغيّر مفتاح الودجت — ثابت actions_textarea_widget
    try:
        ver = int(st.session_state.get(PROC_TA_VER) or 0)
    except (TypeError, ValueError):
        ver = 0
    try:
        rev = int(st.session_state.get(PROCEDURES_REV) or 0)
    except (TypeError, ValueError):
        rev = 0
    synced = max(ver, rev)
    st.session_state[PROC_TA_VER] = synced
    st.session_state[PROCEDURES_REV] = synced


def _procedures_widget_key() -> str:
    """مفتاح ثابت لنص الإجراءات — لا يتغيّر مع rerun حتى لا يُفقد التعديل اليدوي."""
    return ACTIONS_TEXTAREA_WIDGET


def _bump_procedures_rev() -> None:
    """للتوافق فقط — لا يغيّر مفتاح الودجت الثابت."""
    try:
        new_ver = int(st.session_state.get(PROC_TA_VER) or st.session_state.get(PROCEDURES_REV) or 0) + 1
    except (TypeError, ValueError):
        new_ver = 1
    st.session_state[PROC_TA_VER] = new_ver
    st.session_state[PROCEDURES_REV] = new_ver


def _procedures_is_manual() -> bool:
    return bool(st.session_state.get(ACTIONS_MANUAL_LOCKED)) or bool(
        st.session_state.get(PROCEDURES_IS_MANUAL)
    )


def _dedupe_procedure_bodies(bodies) -> list:
    """أزل الأسطر المتطابقة قبل الترقيم مع الإبقاء على الترتيب."""
    out = []
    seen = set()
    for body in bodies or []:
        clean = str(body or "").strip()
        clean = re.sub(r"^\d+\s*[-–—.)]\s*", "", clean).strip()
        if not clean:
            continue
        key = re.sub(r"\s+", " ", clean)
        if key in seen:
            continue
        seen.add(key)
        out.append(clean)
    return out


def _build_procedures_text_from_selection(selected_keys=None) -> str:
    """ابنِ نص الإجراءات من المفاتيح المختارة مع إزالة التكرار قبل الترقيم."""
    if selected_keys is None:
        selected_keys = [
            key for key in (st.session_state.get("selected_actions_multi") or [])
            if "ACTIONS_SCENARIOS" in globals() and key in ACTIONS_SCENARIOS
        ]
    else:
        selected_keys = [
            key for key in selected_keys
            if "ACTIONS_SCENARIOS" in globals() and key in ACTIONS_SCENARIOS
        ]
    if not selected_keys:
        return ""
    try:
        deaths_count = int(st.session_state.get("p1_acc_deaths") or 0)
    except (TypeError, ValueError):
        deaths_count = 0
    bodies = []
    for key in selected_keys:
        if "action_scenario_text" in globals():
            text = action_scenario_text(key, deaths_count)
        else:
            text = ACTIONS_SCENARIOS[key]
            try:
                num = int(str(key).strip().split(".", 1)[0].strip())
            except (TypeError, ValueError):
                num = -1
            if 20 <= num <= 26 and deaths_count >= 2:
                text = (
                    str(text)
                    .replace("جثمان المتوفى", "جثامين المتوفين")
                    .replace("للمتوفى", "للمتوفين")
                    .replace("المتوفى", "المتوفين")
                )
        for part in str(text or "").splitlines():
            bodies.append(part)
    deduped = _dedupe_procedure_bodies(bodies)
    lines = []
    for idx, body in enumerate(deduped, start=1):
        lines.append(f"{idx}- {body}")
    return "\n".join(lines)


def _write_saved_procedures(
    text: str,
    *,
    mark_manual: bool | None = None,
    bump_rev: bool = False,
    sync_widget: bool = True,
) -> None:
    if (
        mark_manual is False
        and st.session_state.get("_persisted_actions_locked")
        and not st.session_state.get("_allow_actions_template_write")
    ):
        return
    cleaned = str(text or "")
    st.session_state[SAVED_PROCEDURES_TEXT] = cleaned
    st.session_state[ACTIONS_FINAL_TEXT] = cleaned
    # مرآة للتوافق مع المسارات القديمة
    st.session_state["actions_taken_editor"] = cleaned
    try:
        st.session_state["final_actions_html"] = build_final_actions_html(cleaned)
    except Exception:
        st.session_state["final_actions_html"] = ""
    if mark_manual is True:
        st.session_state[PROCEDURES_IS_MANUAL] = True
        st.session_state[ACTIONS_MANUAL_LOCKED] = True
    elif mark_manual is False:
        st.session_state[PROCEDURES_IS_MANUAL] = False
        st.session_state[ACTIONS_MANUAL_LOCKED] = False
    if sync_widget:
        # حدّث الودجت الثابت قبل الرسم فقط — لا تستخدم value= مع key=
        st.session_state[ACTIONS_TEXTAREA_WIDGET] = cleaned
    if bump_rev:
        _bump_procedures_rev()
    st.session_state["_persisted_actions_final_text"] = cleaned
    if mark_manual is True:
        st.session_state["_persisted_actions_locked"] = True
    elif mark_manual is False:
        st.session_state["_persisted_actions_locked"] = False
    try:
        deaths_count = int(st.session_state.get("p1_acc_deaths") or 0)
    except (TypeError, ValueError):
        deaths_count = 0
    st.session_state["_actions_plural_deaths_sig"] = deaths_count


def _sync_actions_widget_into_final(*, lock_if_changed: bool = False) -> str:
    """انسخ قيمة ودجت الإجراءات إلى النص المعتمد للتقرير (قبل A4 / عند مغادرة التبويب)."""
    _ensure_procedures_defaults()
    widget_val = st.session_state.get(ACTIONS_TEXTAREA_WIDGET)
    if widget_val is None:
        # ترحيل من مفتاح الودجت القديم المتغيّر إن وُجد
        for k, v in list(st.session_state.items()):
            if str(k).startswith("procedures_ta_") and not _is_blank_form_value(v):
                widget_val = v
                st.session_state[ACTIONS_TEXTAREA_WIDGET] = str(v)
                break
    if widget_val is None:
        return str(
            st.session_state.get(ACTIONS_FINAL_TEXT)
            or st.session_state.get(SAVED_PROCEDURES_TEXT)
            or ""
        )
    text = str(widget_val)
    prev = str(
        st.session_state.get(ACTIONS_FINAL_TEXT)
        or st.session_state.get(SAVED_PROCEDURES_TEXT)
        or ""
    )
    if text != prev:
        _write_saved_procedures(
            text,
            mark_manual=True if (lock_if_changed or _procedures_is_manual()) else None,
            bump_rev=False,
            sync_widget=False,
        )
    else:
        # ثبّت المرايا حتى لو تطابق النص
        st.session_state[ACTIONS_FINAL_TEXT] = text
        st.session_state[SAVED_PROCEDURES_TEXT] = text
        st.session_state["actions_taken_editor"] = text
        try:
            st.session_state["final_actions_html"] = build_final_actions_html(text)
        except Exception:
            pass
    return text


def _on_actions_textarea_change() -> None:
    """on_change: اعتماد الكتابة فوراً في النص النهائي مع تفعيل القفل اليدوي."""
    _write_saved_procedures(
        st.session_state.get(ACTIONS_TEXTAREA_WIDGET, ""),
        mark_manual=True,
        bump_rev=False,
        sync_widget=False,
    )
    try:
        sync_permanent_form_data(reason="procedures_onchange")
    except Exception:
        pass


def _on_actions_save_click() -> None:
    """on_click لزر حفظ النص — يعتمد الودجت ويقفل للطباعة."""
    _write_saved_procedures(
        st.session_state.get(ACTIONS_TEXTAREA_WIDGET, ""),
        mark_manual=True,
        bump_rev=False,
        sync_widget=False,
    )
    st.session_state["_actions_save_toast"] = True
    try:
        sync_permanent_form_data(reason="procedures_save")
    except Exception:
        pass


def _on_actions_restore_click() -> None:
    """on_click لاستعادة القالب التلقائي من البنود المختارة مع تصفير القفل."""
    st.session_state["_allow_actions_template_write"] = True
    restored = _build_procedures_text_from_selection()
    _write_saved_procedures(restored, mark_manual=False, bump_rev=False, sync_widget=True)
    st.session_state["_allow_actions_template_write"] = False
    st.session_state["_persisted_actions_locked"] = False
    sel = [
        key
        for key in (st.session_state.get("selected_actions_multi") or [])
        if "ACTIONS_SCENARIOS" in globals() and key in ACTIONS_SCENARIOS
    ]
    st.session_state[PREV_SELECTED_PROCS] = list(sel)
    st.session_state[PREV_ACTIONS_SELECTION] = list(sel)
    try:
        sync_permanent_form_data(reason="procedures_restore")
    except Exception:
        pass


def _write_actions_editor(cur_acts):
    """كتابة من مزامنة الإصابات/الوفيات — مع دمج ذكي إن is_manual."""
    if "ACTIONS_SCENARIOS" not in globals():
        st.session_state["_pending_actions_text"] = True
        return
    _ensure_procedures_defaults()
    new_keys = [
        key for key in (cur_acts or [])
        if key in ACTIONS_SCENARIOS
    ]
    prev_keys = list(
        st.session_state.get(PREV_ACTIONS_SELECTION)
        or st.session_state.get(PREV_SELECTED_PROCS)
        or []
    )
    if tuple(prev_keys) == tuple(new_keys):
        return
    if _procedures_is_manual():
        current = str(
            st.session_state.get(ACTIONS_FINAL_TEXT)
            or st.session_state.get(SAVED_PROCEDURES_TEXT)
            or ""
        )
        merged = _smart_merge_procedures_text(prev_keys, new_keys, current)
        if merged != current:
            _write_saved_procedures(merged, mark_manual=True, bump_rev=False, sync_widget=True)
    else:
        text = _build_procedures_text_from_selection(new_keys)
        _write_saved_procedures(text, mark_manual=False, bump_rev=False, sync_widget=True)
    st.session_state[PREV_SELECTED_PROCS] = list(new_keys)
    st.session_state[PREV_ACTIONS_SELECTION] = list(new_keys)

_VEHICLE_ORDINALS_AR = {
    1: "الأولى",
    2: "الثانية",
    3: "الثالثة",
    4: "الرابعة",
    5: "الخامسة",
    6: "السادسة",
    7: "السابعة",
    8: "الثامنة",
    9: "التاسعة",
    10: "العاشرة",
}

def _clean_title_fragment(value) -> str:
    if value is None:
        return ""
    try:
        missing = pd.isna(value)
        if bool(missing) and getattr(missing, "shape", None) is None:
            return ""
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    if text.lower() in ("none", "nan", "<na>"):
        return ""
    return text

def _party_row_for_index(parties, party_index: int):
    rows = list(parties or [])
    label = None
    try:
        label = _PARTY_LABELS.get(party_index)
    except Exception:
        label = None
    if not label:
        label = f"الطرف {party_index}" if party_index > 2 else ("الطرف الأول" if party_index == 1 else "الطرف الثاني")
    for row in rows:
        if not isinstance(row, dict):
            continue
        if _clean_title_fragment(row.get("الطرف")) == label:
            return row
    if 0 <= party_index - 1 < len(rows) and isinstance(rows[party_index - 1], dict):
        return rows[party_index - 1]
    return {}

def _driver_name_for_party_index(parties, party_index: int) -> str:
    row = _party_row_for_index(parties, party_index)
    role = _clean_title_fragment(row.get("المشاركة")) if row else ""
    if row and not _is_non_driver_role(role):
        name = _clean_title_fragment(row.get("الاسم"))
        if name:
            return name
    # احتياطي: السائق رقم n من قائمة السائقين فقط
    drivers = []
    for item in parties or []:
        if not isinstance(item, dict):
            continue
        if _is_non_driver_role(item.get("المشاركة")):
            continue
        drivers.append(item)
    if 0 <= party_index - 1 < len(drivers):
        return _clean_title_fragment(drivers[party_index - 1].get("الاسم"))
    return ""

def _vehicle_type_for_party_index(vehicles, party_index: int) -> str:
    rows = list(vehicles or [])
    want = _PARTY_LABELS.get(int(party_index) or 1, f"الطرف {party_index}") if "_PARTY_LABELS" in globals() else ""
    if want:
        for r in rows:
            if isinstance(r, dict) and _clean_title_fragment(r.get("الطرف")) == want:
                return _clean_title_fragment(r.get("نوع المركبة"))
    if 0 <= party_index - 1 < len(rows) and isinstance(rows[party_index - 1], dict):
        return _clean_title_fragment(rows[party_index - 1].get("نوع المركبة"))
    return ""

def build_driver_party_title(party_index: int, parties=None, vehicles=None) -> str:
    """صيغة صفة الطرف: قائد المركبة الأولى (النوع) / الاسم — بدون زوائد إن نقص الاسم أو النوع."""
    ordinal = _VEHICLE_ORDINALS_AR.get(int(party_index) or 1, str(party_index))
    parties = parties if parties is not None else (st.session_state.get("parties") or [])
    vehicles = vehicles if vehicles is not None else (st.session_state.get("vehicles") or [])
    party_row = _party_row_for_index(parties, int(party_index) or 1) or {}
    if _is_pedestrian_party(party_row):
        name = _clean_party_text(party_row.get("الاسم"))
        base = "عابر الطريق (المشاة)"
        return f"{base} / {name}" if name else base
    if _is_fleeing_unknown_party(party_row):
        base = f"قائد المركبة {ordinal} (مجهول / هارب)"
        name = _clean_party_text(party_row.get("الاسم")) or FLEEING_UNKNOWN_NAME
        return f"{base} / {name}"
    base = f"قائد المركبة {ordinal}"
    name = _driver_name_for_party_index(parties, party_index)
    veh_type = _vehicle_type_for_party_index(vehicles, party_index)
    if name and veh_type:
        return f"{base} ({veh_type}) / {name}"
    if name:
        return f"{base} / {name}"
    return base

def _is_auto_managed_party_title(current: str, party_index: int) -> bool:
    text = _clean_title_fragment(current)
    ordinal = _VEHICLE_ORDINALS_AR.get(int(party_index) or 1, str(party_index))
    base = f"قائد المركبة {ordinal}"
    defaults = {
        1: {
            "",
            "قائد المركبة الأولى (الطرف الأول)",
            "قائد المركبة الأولى",
            DEFAULT_REPORT_STATE.get("p1_title_input", "قائد المركبة الأولى (الطرف الأول)"),
        },
        2: {
            "",
            "قائد المركبة الثانية (الطرف الثاني)",
            "قائد المركبة الثانية",
            DEFAULT_REPORT_STATE.get("p2_role_select", "قائد المركبة الثانية (الطرف الثاني)"),
        },
    }
    if text in defaults.get(party_index, {""}):
        return True
    last_auto = _clean_title_fragment(st.session_state.get(f"_last_auto_party_title_{party_index}"))
    if last_auto and text == last_auto:
        return True
    if text.startswith(base):
        return True
    return False

def refresh_party_role_titles(
    parties=None,
    vehicles=None,
    force: bool = False,
    update_widget_state: bool = True,
):
    """تحديث صفات الأطراف في الجلسة فور تعديل/اعتماد جداول الأطراف والمركبات.

    عند update_widget_state=False (معاينة/طباعة A4 بعد رسم الحقول): يُحسب قاموس المسميات فقط
    دون أي كتابة على مفاتيح الودجات مثل p1_title_input / p2_role_select / p2_custom_title.
    """
    parties = parties if parties is not None else (st.session_state.get("parties") or [])
    vehicles = vehicles if vehicles is not None else (st.session_state.get("vehicles") or [])
    titles = {}
    max_n = max(len(parties or []), len(vehicles or []), 2)
    for idx in range(1, min(max_n, 10) + 1):
        title = build_driver_party_title(idx, parties=parties, vehicles=vehicles)
        titles[idx] = title
        if update_widget_state:
            st.session_state[f"party_role_title_{idx}"] = title
            st.session_state[f"_last_auto_party_title_{idx}"] = title
    if not update_widget_state:
        # مسار القراءة فقط بعد رسم الودجات — لا تلمس session_state للودجات
        return titles
    t1 = titles.get(1) or build_driver_party_title(1, parties=parties, vehicles=vehicles)
    t2 = titles.get(2) or build_driver_party_title(2, parties=parties, vehicles=vehicles)
    cur1 = str(st.session_state.get("p1_title_input") or "")
    if force or _is_auto_managed_party_title(cur1, 1):
        st.session_state["p1_title_input"] = t1
    cur2_select = str(st.session_state.get("p2_role_select") or "")
    pedestrian = "عابر الطريق (المشاة)"
    bike = "قائد الدراجة النارية / الهوائية"
    custom = "تحديد صفة مخصصة"
    if cur2_select in (pedestrian, bike, custom):
        pass
    elif force or _is_auto_managed_party_title(cur2_select, 2):
        st.session_state["p2_role_select"] = t2
    if st.session_state.get("p2_role_select") == custom:
        cur_custom = str(st.session_state.get("p2_custom_title") or "")
        if force or _is_auto_managed_party_title(cur_custom, 2) or cur_custom in ("", "الطرف الثاني"):
            st.session_state["p2_custom_title"] = t2
    return titles

# رأي المسؤولية المحفوظ (A4) + ترحيل صياغة إعفاء 0% القديمة
SAVED_OPINION_TEXT = "saved_opinion_text"
_OLD_ZERO_RATIO_ART50_PHRASE = "لقاء استيفاء المادة (50)"
_OLD_ZERO_RATIO_OPINION_RE = re.compile(
    # (.*) جشعة مع تراجع حتى ") عن الحادث" لدعم صفة فيها أقواس مثل (سيدان)
    r"عدم مسؤولية\s*\((.*)\)\s*عن الحادث\s*\(نسبة المسؤولية\s*0%\s*\)،?\s*"
    r"ويُعفى قائد المركبة من المسؤولية لقاء استيفاء المادة\s*\(\s*50\s*\)\s*من نظام المرور\.?",
    re.UNICODE,
)


def _liability_intro_text() -> str:
    intro_text = (
        "بعد المعاينة واستكمال إجراءات الاستدلال، واستناداً إلى المادة (60) من نظام المرور "
        "والفقرة (60/2) من لائحته التنفيذية، تتحدد مسؤولية الحادث على النحو الآتي:"
    )
    return intro_text


def _liability_party_first_line(ordinal, pct, party_info) -> str:
    if int(pct) > 0:
        party_first_line = (
            f"{ordinal}: تقع مسؤولية الحادث على {party_info} بنسبة ({pct}%)؛ "
            f"وذلك للمخالفات النظامية الآتية:"
        )
    else:
        party_first_line = (
            f"{ordinal}: لا تقع مسؤولية في الحادث على {party_info} (بنسبة 0%)، "
            f"وتُخلى مسؤوليته من الحادث لعدم ثبوت خطأ أو إهمال من جانبه."
        )
    return party_first_line


def _liability_zero_ratio_body(party_info) -> str:
    return (
        f"لا تقع مسؤولية في الحادث على {party_info} (بنسبة 0%)، "
        f"وتُخلى مسؤوليته من الحادث لعدم ثبوت خطأ أو إهمال من جانبه."
    )


def _migrate_old_zero_ratio_opinion_text(text: str) -> str:
    """رحّل صياغة الإعفاء القديمة (المادة 50) إلى صيغة لا تقع مسؤولية 0%."""
    raw = str(text or "")
    if not raw or _OLD_ZERO_RATIO_ART50_PHRASE not in raw:
        return raw
    updated = _OLD_ZERO_RATIO_OPINION_RE.sub(
        r"لا تقع مسؤولية في الحادث على \1 (بنسبة 0%)، وتُخلى مسؤوليته من الحادث لعدم ثبوت خطأ أو إهمال من جانبه.",
        raw,
    )
    updated = updated.replace(
        "ويُعفى قائد المركبة من المسؤولية لقاء استيفاء المادة (50) من نظام المرور.",
        "لا تقع مسؤولية في الحادث على قائد المركبة (بنسبة 0%)، وتُخلى مسؤوليته من الحادث لعدم ثبوت خطأ أو إهمال من جانبه.",
    )
    updated = updated.replace(
        "لقاء استيفاء المادة (50) من نظام المرور",
        "وتُخلى مسؤوليته من الحادث لعدم ثبوت خطأ أو إهمال من جانبه",
    )
    return updated


_OLD_LIABILITY_CONVICTED_HEADING_RE = re.compile(
    r"(?:<strong>)?(أولاً|ثانياً):(?:</strong>)?\s*"
    r"تقع مسؤولية الحادث على (.+?) بنسبة \((\d+)%\)؛ لمخالفته الأحكام النظامية الآتية:",
    re.UNICODE,
)
_PREV_LIABILITY_CONVICTED_HEADING_RE = re.compile(
    r"(?:<strong>)?(أولاً|ثانياً):(?:</strong>)?\s*"
    r"تحديد المسؤولية بنسبة \((\d+)%\) على (.+?)؛ "
    r"وذلك للمخالفات النظامية الآتية:",
    re.UNICODE,
)
_OLD_LIABILITY_INNOCENT_HEADING_RE = re.compile(
    r"(?:<strong>)?(أولاً|ثانياً):(?:</strong>)?\s*"
    r"يُعفى (.+?) من أي مسؤولية تجاه الحادث المروري\s*"
    r"استناداً إلى المادة \(60\) من نظام المرور والفقرة \(60/2\) من لائحته التنفيذية\.",
    re.UNICODE,
)
_PREV_LIABILITY_INNOCENT_HEADING_RE = re.compile(
    r"(?:<strong>)?(أولاً|ثانياً):(?:</strong>)?\s*"
    r"تحديد المسؤولية بنسبة \(0%\) على (.+?)، "
    r"وإخلاء مسؤوليته من الحادث لعدم ثبوت خطأ أو إهمال من جانبه\.",
    re.UNICODE,
)


def _migrate_liability_print_formulas(text: str) -> str:
    """رحّل ديباجة الرأي وأسطر الأطراف القديمة إلى الصيغ الحرفية المطبوعة."""
    raw = str(text or "")
    if not raw:
        return raw
    updated = _migrate_old_zero_ratio_opinion_text(raw)
    updated = updated.replace(
        "تتحدد المسؤولية على النحو الآتي:",
        "تتحدد مسؤولية الحادث على النحو الآتي:",
    )

    def _conv_repl(match):
        ordinal = match.group(1)
        party_info = html.unescape(match.group(2))
        pct = int(match.group(3) or 0)
        return html.escape(_liability_party_first_line(ordinal, pct, party_info)) if "<" in raw else (
            _liability_party_first_line(ordinal, pct, party_info)
        )

    def _inn_repl(match):
        ordinal = match.group(1)
        party_info = html.unescape(match.group(2))
        line = _liability_party_first_line(ordinal, 0, party_info)
        return html.escape(line) if "<" in raw else line

    def _prev_conv_repl(match):
        ordinal = match.group(1)
        pct = int(match.group(2) or 0)
        party_info = html.unescape(match.group(3))
        return html.escape(_liability_party_first_line(ordinal, pct, party_info)) if "<" in raw else (
            _liability_party_first_line(ordinal, pct, party_info)
        )

    def _prev_inn_repl(match):
        ordinal = match.group(1)
        party_info = html.unescape(match.group(2))
        line = _liability_party_first_line(ordinal, 0, party_info)
        return html.escape(line) if "<" in raw else line

    updated = _OLD_LIABILITY_CONVICTED_HEADING_RE.sub(_conv_repl, updated)
    updated = _PREV_LIABILITY_CONVICTED_HEADING_RE.sub(_prev_conv_repl, updated)
    updated = _OLD_LIABILITY_INNOCENT_HEADING_RE.sub(_inn_repl, updated)
    updated = _PREV_LIABILITY_INNOCENT_HEADING_RE.sub(_prev_inn_repl, updated)

    def _prev_zero_body_repl(match):
        party_info = html.unescape(match.group(1))
        body = _liability_zero_ratio_body(party_info)
        return html.escape(body) if "<" in raw else body

    updated = re.sub(
        r"تحديد المسؤولية بنسبة \(0%\) على (.+?)، "
        r"وإخلاء مسؤوليته من الحادث لعدم ثبوت خطأ أو إهمال من جانبه\.",
        _prev_zero_body_repl,
        updated,
    )
    # صيغة يُعفى بلا ترقيم أولاً/ثانياً
    def _bare_inn_repl(match):
        party_info = html.unescape(match.group(1))
        body = _liability_zero_ratio_body(party_info)
        return html.escape(body) if "<" in raw else body

    updated = re.sub(
        r"يُعفى (.+?) من أي مسؤولية تجاه الحادث المروري\s*"
        r"استناداً إلى المادة \(60\) من نظام المرور والفقرة \(60/2\) من لائحته التنفيذية\.",
        _bare_inn_repl,
        updated,
    )
    return updated


def _refresh_saved_opinion_text(html_out: str) -> str:
    """حدّث liability_html وsaved_opinion_text بعد ترحيل الصياغة القديمة."""
    migrated = _migrate_liability_print_formulas(html_out)
    st.session_state["liability_html"] = migrated
    st.session_state[SAVED_OPINION_TEXT] = migrated
    return migrated


def _migrate_saved_opinion_texts_in_session() -> None:
    """حدّث saved_opinion_text / liability_html القديمين في الجلسة والظل."""
    for key in (SAVED_OPINION_TEXT, "liability_html", "legal_opinion"):
        if key not in st.session_state:
            continue
        cur = st.session_state.get(key)
        if not isinstance(cur, str) or not cur:
            continue
        migrated = _migrate_liability_print_formulas(cur)
        if migrated != cur:
            st.session_state[key] = migrated
    # مزامنة المرآة
    opinion = st.session_state.get(SAVED_OPINION_TEXT) or st.session_state.get("liability_html")
    if isinstance(opinion, str) and opinion:
        st.session_state[SAVED_OPINION_TEXT] = opinion
        st.session_state["liability_html"] = opinion
    shadow = st.session_state.get("_PERMANENT_FORM_DATA_")
    if isinstance(shadow, dict):
        changed = False
        for key in (SAVED_OPINION_TEXT, "liability_html", "legal_opinion"):
            cur = shadow.get(key)
            if not isinstance(cur, str) or not cur:
                continue
            migrated = _migrate_liability_print_formulas(cur)
            if migrated != cur:
                shadow[key] = migrated
                changed = True
        if changed:
            st.session_state["_PERMANENT_FORM_DATA_"] = shadow


# خيارات الحقوق الخاصة والعامة (صفحة 3 / A4)
RIGHTS_BOTH_PUBLIC_PRIVATE = "قيام الحقين العام والخاص معاً (إصابات / وفاة / مخالفة جسيمة)"
RIGHTS_PUBLIC_LAPSE_PRIVATE_STANDS = "انقضاء الحق العام لوفاة المتسبب، وقيام الحق الخاص"
RIGHTS_PUBLIC_LAPSE_NO_PRIVATE = "انقضاء الحق العام لوفاة المتسبب، ولا يوجد حق خاص"
RIGHTS_CUSTOM_OPTION = "تحديد حقوق مخصصة"
RIGHTS_STATUS_OPTIONS = (
    "انقضاء الحق الخاص بالتنازل والصلح، ولا يوجد حق عام",
    "قيام الحق الخاص فقط (تنازل أو صلح)",
    "قيام الحق الخاص فقط (مطالبة تأمينية / تقدير)",
    "قيام الحق الخاص فقط (إحالة للمحكمة المرورية)",
    RIGHTS_BOTH_PUBLIC_PRIVATE,
    "قيام الحق العام فقط (مع التنازل عن الحق الخاص)",
    "قيام حق مالي لجهة عامة / خاصة (تلفيات ممتلكات)",
    RIGHTS_PUBLIC_LAPSE_PRIVATE_STANDS,
    RIGHTS_PUBLIC_LAPSE_NO_PRIVATE,
    RIGHTS_CUSTOM_OPTION,
)
# لا تُستبدل تلقائياً بـ «قيام الحقين…» عند تغيّر الإصابات/الوفيات
RIGHTS_USER_LOCKED_OPTIONS = frozenset({
    RIGHTS_PUBLIC_LAPSE_PRIVATE_STANDS,
    RIGHTS_PUBLIC_LAPSE_NO_PRIVATE,
    RIGHTS_CUSTOM_OPTION,
})


def sync_cross_page_smart_links(
    injuries_count: int,
    deaths_count: int,
    veh1_type: str = "",
    veh2_type: str = "",
    p1_title_key: str = "p1_title_input",
    sketch_leg1_key: str = None,
    sketch_leg2_key: str = None,
):
    v1 = str(veh1_type or "").strip()
    v2 = str(veh2_type or "").strip()
    refresh_party_role_titles(force=False)
    if v1 and v1.lower() != "none":
        if sketch_leg1_key and st.session_state.get(sketch_leg1_key, "") in ("", "المركبة الأولى", "المركبة الأولى (الطرف الأول)"):
            st.session_state[sketch_leg1_key] = f"المركبة الأولى ({v1})"
    if v2 and v2.lower() != "none":
        if sketch_leg2_key and st.session_state.get(sketch_leg2_key, "") in ("", "المركبة الثانية", "المركبة الثانية (الطرف الثاني)"):
            st.session_state[sketch_leg2_key] = f"المركبة الثانية ({v2})"
    prev_sig = st.session_state.get("_last_casualty_sig", (0, 0))
    curr_sig = (int(injuries_count or 0), int(deaths_count or 0))
    if curr_sig != prev_sig:
        st.session_state["_last_casualty_sig"] = curr_sig
        deaths_n = curr_sig[1]
        injuries_n = curr_sig[0]
        # لا تُعد فرض «قيام الحقين…» إن اختار المستخدم انقضاء الحق العام لوفاة المتسبب أو حقوقاً مخصصة
        cur_rights = str(st.session_state.get("rights_sel") or st.session_state.get("_persisted_rights_status") or "")
        rights_locked = cur_rights in RIGHTS_USER_LOCKED_OPTIONS
        nature_held = bool(str(st.session_state.get("_persisted_accident_classification") or "").strip())
        rights_held = bool(str(st.session_state.get("_persisted_rights_status") or "").strip())
        actions_held = bool(st.session_state.get("_persisted_actions_locked")) or _procedures_is_manual()
        if deaths_n > 0:
            if not nature_held:
                st.session_state["acc_nature_sel"] = "حادث مروري جسيم (وفاة)"
            if not rights_locked and not rights_held:
                st.session_state["rights_sel"] = RIGHTS_BOTH_PUBLIC_PRIVATE
                st.session_state["rights_status"] = RIGHTS_BOTH_PUBLIC_PRIVATE
            if not actions_held:
                death_key = "5. حادث وفاة (إيداع الجثمان وتوقيف وإحالة للنيابة العامة)"
                cur_acts = list(st.session_state.get("selected_actions_multi", []))
                if death_key not in cur_acts:
                    cur_acts = [a for a in cur_acts if not str(a).startswith("1. صلح")] + [death_key]
                    st.session_state["selected_actions_multi"] = cur_acts
                _write_actions_editor(cur_acts)
        elif injuries_n > 0:
            if not nature_held:
                st.session_state["acc_nature_sel"] = "حادث مروري جسيم (إصابات)"
            if not rights_locked and not rights_held:
                st.session_state["rights_sel"] = RIGHTS_BOTH_PUBLIC_PRIVATE
                st.session_state["rights_status"] = RIGHTS_BOTH_PUBLIC_PRIVATE
            if not actions_held:
                inj_key = "4. حادث إصابات (إسعاف وطلب تقارير طبية)"
                cur_acts = list(st.session_state.get("selected_actions_multi", []))
                if inj_key not in cur_acts:
                    cur_acts = [a for a in cur_acts if not str(a).startswith("1. صلح")] + [inj_key]
                    st.session_state["selected_actions_multi"] = cur_acts
                _write_actions_editor(cur_acts)

def flush_pending_casualty_actions():
    if not st.session_state.pop("_pending_actions_text", False):
        return
    if "ACTIONS_SCENARIOS" not in globals():
        st.session_state["_pending_actions_text"] = True
        return
    cur_acts = list(st.session_state.get("selected_actions_multi") or [])
    _write_actions_editor(cur_acts)

def _blank_parties():
    return [
        {"الطرف": "الطرف الأول", "الاسم": "", "الهوية / الإقامة": "", "الهوية": "", "المشاركة": "", "الحالة": "", "التأهيل": ""},
        {"الطرف": "الطرف الثاني", "الاسم": "", "الهوية / الإقامة": "", "الهوية": "", "المشاركة": "", "الحالة": "", "التأهيل": ""},
    ]

def _blank_vehicles():
    return [
        {
            "الطرف": "الطرف الأول",
            "نوع المركبة": "",
            "رقم اللوحة": "",
            "الرقم التسلسلي": "",
            "نوع الترخيص": "",
            "التأمين": "",
            "ملكية المركبة": "السائق هو المالك",
        },
        {
            "الطرف": "الطرف الثاني",
            "نوع المركبة": "",
            "رقم اللوحة": "",
            "الرقم التسلسلي": "",
            "نوع الترخيص": "",
            "التأمين": "",
            "ملكية المركبة": "السائق هو المالك",
        },
    ]

def get_browser_cid() -> str:
    cid = str(st.session_state.get("browser_cid") or "").strip()
    if cid:
        return cid
    try:
        cid = str(st.query_params.get("cid") or "").strip()
    except Exception:
        cid = ""
    if not cid:
        cid = "local"
    st.session_state["browser_cid"] = cid
    return cid


def get_p1_autosave_path(
    dept_id: str | None = None,
    cid: str | None = None,
    *,
    for_write: bool = False,
) -> Path:
    dept = str(dept_id or st.session_state.get("active_dept_id") or "ardah").strip() or "ardah"
    browser = str(cid or get_browser_cid() or "local").strip() or "local"
    safe_cid = re.sub(r"[^A-Za-z0-9_-]", "", browser)[:48] or "local"
    named = _tenant_root(dept) / f".p1_autosave_draft_{dept}_{safe_cid}.json"
    if for_write:
        return named
    if dept == "ardah":
        legacy = _APP_DIR / ".p1_autosave_draft.json"
        if not named.exists() and legacy.exists():
            return legacy
    return named


P1_AUTOSAVE_PATH = _APP_DIR / ".p1_autosave_draft.json"
PAGE1_STATIC_KEYS = {
    "p1_hdr_number": "",
    "p1_hdr_date": "",
    "p1_hdr_attachments": "",
    "p1_hdr_subject": "تقرير حادث مروري",
    "p1_acc_number": "",
    "p1_acc_day": "",
    "p1_acc_month": "",
    "p1_acc_year": "1448",
    "p1_acc_date": "",
    "p1_acc_time": "",
    "p1_acc_location": "",
    "p1_acc_type": "تصادم مركبتين",
    "p1_acc_injuries": 0,
    "p1_acc_deaths": 0,
    "p1_acc_weather": "صحو",
    "p1_acc_cause": "",
    "p1_parties_count": 2,
    "p1_dept_region": "",
    "p1_dept_branch": "",
    "hijri_date": "",
    "hijri_manual_date": "",
    "p1_parties_records": _blank_parties(),
    "p1_vehicles_records": _blank_vehicles(),
}
DELETED_VEHICLE_LABELS_KEY = "_manual_deleted_vehicles_v2"
_VEHICLE_CORE_FIELDS = ("نوع المركبة", "رقم اللوحة", "الرقم التسلسلي")
PAGE1_EXTRA_SYNC_KEYS = (
    "p1_acc_type_choice",
    "p1_acc_weather_choice",
    DELETED_VEHICLE_LABELS_KEY,
)
_PARTY_LABELS = {
    1: "الطرف الأول",
    2: "الطرف الثاني",
    3: "الطرف الثالث",
    4: "الطرف الرابع",
    5: "الطرف الخامس",
    6: "الطرف السادس",
    7: "الطرف السابع",
    8: "الطرف الثامن",
    9: "الطرف التاسع",
    10: "الطرف العاشر",
}

def get_dynamic_party_keys(max_parties: int = 10) -> dict:
    dyn_keys = {}
    for i in range(1, max_parties + 1):
        dyn_keys[f"p1_party_name_{i}"] = ""
        dyn_keys[f"p1_party_id_{i}"] = ""
        dyn_keys[f"p1_party_role_{i}"] = "سائق"
        dyn_keys[f"p1_party_health_{i}"] = "سليم"
        dyn_keys[f"p1_party_qual_{i}"] = "مؤهل للقيادة"
        dyn_keys[f"p1_veh_type_{i}"] = ""
        dyn_keys[f"p1_veh_plate_{i}"] = ""
        dyn_keys[f"p1_veh_serial_{i}"] = ""
        dyn_keys[f"p1_veh_reg_{i}"] = "خصوصي"
        dyn_keys[f"p1_veh_ins_{i}"] = "ساري"
        dyn_keys[f"p1_veh_own_{i}"] = "السائق هو المالك"
    return dyn_keys

ALL_PAGE1_DEFAULTS = {**PAGE1_STATIC_KEYS, **get_dynamic_party_keys(10)}
_PARTY_TABLE_COLUMNS = [
    ("الطرف", "الأطراف"),
    ("الاسم", "الاسم"),
    ("الهوية / الإقامة", "الهوية / الإقامة"),
    ("المشاركة", "نوع المشاركة"),
    ("الحالة", "الحالة الصحية"),
    ("التأهيل", "تأهيل للقيادة"),
]
_VEHICLE_TABLE_COLUMNS = [
    ("الطرف", "الأطراف"),
    ("نوع المركبة", "نوع المركبة"),
    ("رقم اللوحة", "رقم اللوحة"),
    ("الرقم التسلسلي", "الرقم التسلسلي"),
    ("نوع الترخيص", "نوع الترخيص"),
    ("التأمين", "التأمين"),
    ("ملكية المركبة", "ملكية المركبة"),
]
MAIN_TAB_OPTIONS = [
    "1️⃣ البيانات والأطراف",
    "2️⃣ الموقع واستوديو الكروكي",
    "3️⃣ الوصف والمسؤولية والإجراءات",
    "4️⃣ المرفقات والطباعة النهائية (A4)",
]

def _clone_page1_value(value):
    if isinstance(value, list):
        return [dict(item) if isinstance(item, dict) else item for item in value]
    if isinstance(value, dict):
        return dict(value)
    return value

QUALIFICATION_EXEMPT = "➖ لا يُطالب برخصة"
QUALIFICATION_FLEEING = "غير معروف (هروب)"
QUALIFICATION_UNKNOWN = "غير معروف"
QUALIFICATION_EXPIRED = "رخصة منتهية"
EXPIRED_LICENSE_OFFICIAL_LINE = (
    "المادة (33) من نظام المرور والفقرة (9) من جدول المخالفات رقم (3) الملحق بالنظام، "
    "والتي تنص على: ( القيادة برخصة قيادة صلاحيتها منتهية )."
)
EXPIRED_LICENSE_DECEASED_LINE = (
    "علماً بأن المخالفات المرورية الإدارية تسقط عن المتوفى بموجب المادة (79/2) من نظام المرور، "
    "دون إخلال بما يتقرر للحقوق الخاصة شرعاً ونظاماً."
)
OWNERSHIP_DRIVER_IS_OWNER = "السائق هو المالك"
OWNERSHIP_DRIVER_NOT_OWNER = "السائق غير المالك"
OWNERSHIP_OPTIONS = [OWNERSHIP_DRIVER_IS_OWNER, OWNERSHIP_DRIVER_NOT_OWNER]
OWNER_AUTH_NONE = "بدون تفويض نظامي"
OWNER_AUTH_YES = "بتفويض"
OWNER_AUTH_OPTIONS = [OWNER_AUTH_NONE, OWNER_AUTH_YES]
PERSISTED_VEHICLE_OWNERSHIP = "_persisted_vehicle_ownership"
INSURANCE_OWNER_DRIVER_LINE = (
    "المادة (8/ج) من نظام المرور والفقرة (3) من جدول المخالفات رقم (1) الملحق بالنظام، "
    "والتي تنص على: ( يلزم كل مالك مركبة بالتأمين على مركبته، وتحدد اللائحة الأحكام المنظمة لذلك )، "
    "وذلك بصفته مالكاً للمركبة لعدم وجود تأمين سارٍ لها."
)
QUALIFICATION_OPTIONS = [
    "مؤهل للقيادة",
    QUALIFICATION_EXPIRED,
    "غير مؤهل للقيادة",
    QUALIFICATION_FLEEING,
    QUALIFICATION_UNKNOWN,
    QUALIFICATION_EXEMPT,
]
HEALTH_OPTIONS = ["", "سليم", "مصاب", "متوفي", "غير معروف"]
VEHICLE_REG_OPTIONS = ["", "خصوصي", "نقل خاص", "نقل عام", "دراجة آلية", "غير معروف", "لا ينطبق"]
VEHICLE_INS_OPTIONS = ["", "ساري", "مؤمنة", "غير مؤمنة", "غير معروف", "لا ينطبق"]
NON_DRIVER_ROLES = {"راكب", "مرافق", "مشاة", "غير سائق"}
FLEEING_UNKNOWN_NAME = "لاذ بالفرار من موقع الحادث"
FLEEING_UNKNOWN_VEHICLE_TYPE = "غير معروف (مركبة هاربة)"
FLEEING_DAMAGE_TEXT = "غير معروفة لفرار المركبة من موقع الحادث"
FLEEING_CARD_BODY = "سائق مجهول | لاذ بالفرار من موقع الحادث"
PEDESTRIAN_CARD_BODY = "مشاة | لا يُطالب برخصة قيادة"
FLEEING_DEATH_ACTION_KEY = (
    "29. التعميم عن المركبة الهاربة وإيداع جثمان المتوفى"
)
FLEEING_DEATH_ACTION_TEXT = (
    "التعميم عن المركبة الهاربة للبحث والتحري ومراجعة الكاميرات الأمنية بمحيط الموقع، "
    "وإيداع جثمان المتوفى ثلاجة الموتى بالمستشفى لاستكمال الإجراءات النظامية"
)
VEHICLE_DELIVERY_ACTION_NUMBERS = frozenset({27, 28})

def _clean_party_text(value) -> str:
    if value is None:
        return ""
    try:
        missing = pd.isna(value)
        if bool(missing) and getattr(missing, "shape", None) is None:
            return ""
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    if text.lower() in ("none", "nan", "<na>"):
        return ""
    return text


PARTY_ID_COLUMN = "الهوية / الإقامة"
VEHICLE_SERIAL_COLUMN = "الرقم التسلسلي"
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


def _clean_id_or_serial_text(value) -> str:
    """نص صريح للهوية والرقم التسلسلي بلا None/NaN وبلا لاحقة .0 الرقمية."""
    if value is None:
        return ""
    try:
        missing = pd.isna(value)
        if bool(missing) and getattr(missing, "shape", None) is None:
            return ""
    except (TypeError, ValueError):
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


def _first_alias_text(row, aliases) -> str:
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


def _normalize_party_identity_row(row) -> dict:
    item = dict(row) if isinstance(row, dict) else {}
    identity = _first_alias_text(item, _PARTY_ID_ALIASES)
    item[PARTY_ID_COLUMN] = identity
    item["الهوية"] = identity
    return item


def _normalize_vehicle_serial_row(row) -> dict:
    item = dict(row) if isinstance(row, dict) else {}
    item[VEHICLE_SERIAL_COLUMN] = _first_alias_text(item, _VEHICLE_SERIAL_ALIASES)
    return item


def _normalize_party_identity_rows(rows) -> list[dict]:
    return [_normalize_party_identity_row(row) for row in (rows or []) if isinstance(row, dict)]


def _normalize_vehicle_serial_rows(rows) -> list[dict]:
    return [_normalize_vehicle_serial_row(row) for row in (rows or []) if isinstance(row, dict)]


def _prepare_party_editor_frame(df) -> pd.DataFrame:
    """جهّز جدول الأطراف للتحرير: المفتاح «الهوية / الإقامة» نص صريح بلا عمود مرآة."""
    if isinstance(df, pd.DataFrame) and not df.empty:
        rows = _normalize_party_identity_rows(_frame_records(df))
    elif isinstance(df, list):
        rows = _normalize_party_identity_rows(df)
    else:
        rows = _normalize_party_identity_rows(st.session_state.get("parties") or _blank_parties())
    columns = [key for key, _label in _PARTY_TABLE_COLUMNS]
    prepared = []
    for row in rows:
        item = {key: row.get(key, "") for key in columns}
        item[PARTY_ID_COLUMN] = _clean_id_or_serial_text(row.get(PARTY_ID_COLUMN, ""))
        prepared.append(item)
    frame = pd.DataFrame(prepared, columns=columns)
    if PARTY_ID_COLUMN in frame.columns:
        frame[PARTY_ID_COLUMN] = frame[PARTY_ID_COLUMN].map(_clean_id_or_serial_text).astype(str)
    return frame


def _prepare_vehicle_editor_frame(df) -> pd.DataFrame:
    """جهّز جدول المركبات للتحرير: «الرقم التسلسلي» نص صريح."""
    if isinstance(df, pd.DataFrame) and not df.empty:
        rows = _normalize_vehicle_serial_rows(_frame_records(df))
    elif isinstance(df, list):
        rows = _normalize_vehicle_serial_rows(df)
    else:
        rows = _normalize_vehicle_serial_rows(st.session_state.get("vehicles") or _blank_vehicles())
    columns = [key for key, _label in _VEHICLE_TABLE_COLUMNS]
    prepared = []
    for row in rows:
        item = dict(row)
        item[VEHICLE_SERIAL_COLUMN] = _clean_id_or_serial_text(row.get(VEHICLE_SERIAL_COLUMN, ""))
        prepared.append(item)
    frame = pd.DataFrame(prepared)
    for key in columns:
        if key not in frame.columns:
            frame[key] = ""
    if VEHICLE_SERIAL_COLUMN in frame.columns:
        frame[VEHICLE_SERIAL_COLUMN] = frame[VEHICLE_SERIAL_COLUMN].map(_clean_id_or_serial_text).astype(str)
    return frame


def _normalize_session_party_vehicle_tables() -> None:
    parties = st.session_state.get("parties")
    if isinstance(parties, list) and parties:
        cleaned = _normalize_party_identity_rows(parties)
        st.session_state.parties = cleaned
        st.session_state.p1_parties_records = _clone_page1_value(cleaned)
    records = st.session_state.get("p1_parties_records")
    if isinstance(records, list) and records:
        st.session_state.p1_parties_records = _normalize_party_identity_rows(records)
    vehicles = st.session_state.get("vehicles")
    if isinstance(vehicles, list) and vehicles:
        cleaned_vehicles = _normalize_vehicle_serial_rows(vehicles)
        st.session_state.vehicles = cleaned_vehicles
        st.session_state.p1_vehicles_records = _clone_page1_value(cleaned_vehicles)
    vehicle_records = st.session_state.get("p1_vehicles_records")
    if isinstance(vehicle_records, list) and vehicle_records:
        st.session_state.p1_vehicles_records = _normalize_vehicle_serial_rows(vehicle_records)

def _is_non_driver_role(role) -> bool:
    text = _clean_party_text(role)
    if not text:
        return False
    if text in NON_DRIVER_ROLES:
        return True
    lowered = text.replace("أ", "ا")
    if "راكب" in text or "مرافق" in text or "مشاة" in text or "عابر" in text:
        return True
    if "غير سائق" in text or "غير سائق" in lowered:
        return True
    if text == "سائق" or text.startswith("سائق") or "قائد" in text:
        return False
    return False


def _is_pedestrian_party(party) -> bool:
    if not isinstance(party, dict):
        return False
    role = _clean_party_text(party.get("المشاركة"))
    return ("مشاة" in role) or ("عابر" in role)


def _is_blank_vehicle_row(veh) -> bool:
    """صف مركبة بلا بيانات أساسية (يتجاهل افتراضات الترخيص/التأمين مثل خصوصي/ساري)."""
    if not isinstance(veh, dict):
        return True
    return not any(_clean_party_text(veh.get(key)) for key in _VEHICLE_CORE_FIELDS)


def _get_deleted_vehicle_labels() -> set[str]:
    raw = st.session_state.get(DELETED_VEHICLE_LABELS_KEY) or []
    if isinstance(raw, set):
        raw = list(raw)
    if not isinstance(raw, (list, tuple)):
        return set()
    return {_clean_party_text(item) for item in raw if _clean_party_text(item)}


_ARABIC_ORDINAL_ALIASES = {
    "1": 1, "اول": 1, "أول": 1, "الاول": 1, "الأول": 1, "طرف اول": 1, "طرف أول": 1, "الطرف الاول": 1, "الطرف الأول": 1,
    "2": 2, "ثاني": 2, "ثانى": 2, "الثاني": 2, "الثانى": 2, "طرف ثاني": 2, "طرف ثانى": 2, "الطرف الثاني": 2, "الطرف الثانى": 2,
    "3": 3, "ثالث": 3, "الثالث": 3, "الطرف الثالث": 3,
    "4": 4, "رابع": 4, "الرابع": 4, "الطرف الرابع": 4,
    "5": 5, "خامس": 5, "الخامس": 5, "الطرف الخامس": 5,
    "6": 6, "سادس": 6, "السادس": 6, "الطرف السادس": 6,
    "7": 7, "سابع": 7, "السابع": 7, "الطرف السابع": 7,
    "8": 8, "ثامن": 8, "الثامن": 8, "الطرف الثامن": 8,
    "9": 9, "تاسع": 9, "التاسع": 9, "الطرف التاسع": 9,
    "10": 10, "عاشر": 10, "العاشر": 10, "الطرف العاشر": 10,
}


def _canonical_party_label(raw, fallback_index: int | None = None) -> str:
    txt = _clean_party_text(raw)
    if txt:
        t = re.sub(r"\s+", " ", re.sub(r"[‎‏‪-‮]", "", txt).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))).strip()
        idx = _ARABIC_ORDINAL_ALIASES.get(t)
        if idx is None:
            m = re.fullmatch(r"(?:الطرف|طرف)?\s*(\d{1,2})", t)
            if m:
                idx = int(m.group(1))
        if idx is not None and idx >= 1:
            return _PARTY_LABELS.get(idx, f"الطرف {idx}")
        return t
    if fallback_index is not None and int(fallback_index) >= 1:
        return _PARTY_LABELS.get(int(fallback_index), f"الطرف {int(fallback_index)}")
    return ""


def _normalize_party_labels_list(rows) -> list[dict]:
    out, used = [], set()
    for idx, item in enumerate(rows or [], start=1):
        if not isinstance(item, dict):
            continue
        row = dict(item)
        raw_lbl = _clean_party_text(row.get("الطرف"))
        role = _clean_party_text(row.get("المشاركة"))
        has_any = any(_clean_party_text(v) for k, v in row.items() if k not in ("الطرف", "المشاركة", "الحالة", "التأهيل"))
        if raw_lbl:
            lbl = _canonical_party_label(raw_lbl, fallback_index=idx)
            row["الطرف"] = lbl
            if not _is_non_driver_role(role):
                used.add(lbl)
        elif has_any or idx <= 2 or role:
            c = idx
            lbl = _canonical_party_label("", fallback_index=c)
            while not _is_non_driver_role(role) and lbl in used and c < 20:
                c += 1
                lbl = _canonical_party_label("", fallback_index=c)
            row["الطرف"] = lbl
            if not _is_non_driver_role(role):
                used.add(lbl)
        out.append(row)
    return out


def _set_deleted_vehicle_labels(labels) -> None:
    st.session_state[DELETED_VEHICLE_LABELS_KEY] = sorted({_canonical_party_label(x) for x in (labels or []) if _clean_party_text(x)})


def _prune_deleted_vehicle_labels(parties) -> set[str]:
    deleted = {_canonical_party_label(x) for x in _get_deleted_vehicle_labels() if _clean_party_text(x)}
    if not deleted:
        return set()
    keep = set()
    for lbl in deleted:
        p = _party_by_label(parties, lbl)
        if p and not _is_non_driver_role(p.get("المشاركة")):
            keep.add(lbl)
    if keep != deleted:
        _set_deleted_vehicle_labels(keep)
    return keep


def _mark_missing_driver_vehicles_as_deleted(parties, vehicle_rows, rendered_labels=None) -> set[str]:
    norm_parties = _normalize_party_labels_list(parties)
    deleted = _prune_deleted_vehicle_labels(norm_parties)
    valid_vehs = [v for v in (vehicle_rows or []) if isinstance(v, dict)]
    driver_cnt = sum(1 for p in norm_parties if isinstance(p, dict) and _canonical_party_label(p.get("الطرف")) and not _is_non_driver_role(p.get("المشاركة")))
    nonblank_cnt = sum(1 for v in valid_vehs if not _is_blank_vehicle_row(v))
    if nonblank_cnt >= driver_cnt and driver_cnt > 0:
        deleted.clear()
        _set_deleted_vehicle_labels(deleted)
        return deleted
    present = {_canonical_party_label(v.get("الطرف")) for v in valid_vehs if _clean_party_text(v.get("الطرف"))}
    deleted.difference_update(present)
    if rendered_labels is not None:
        r_clean = [_canonical_party_label(x) for x in rendered_labels if _clean_party_text(x)]
        if len(valid_vehs) < len(r_clean):
            r_set = set(r_clean)
            for p in norm_parties:
                lbl = _canonical_party_label(p.get("الطرف"))
                if lbl and not _is_non_driver_role(p.get("المشاركة")) and lbl in r_set and lbl not in present:
                    deleted.add(lbl)
    _set_deleted_vehicle_labels(deleted)
    return deleted


def _is_fleeing_unknown_party(party) -> bool:
    """سائق/طرف مجهول أو لاذ بالفرار من الموقع."""
    if not isinstance(party, dict):
        return False
    name = _clean_party_text(party.get("الاسم"))
    identity = _clean_id_or_serial_text(_first_alias_text(party, _PARTY_ID_ALIASES))
    qual = _clean_party_text(party.get("التأهيل"))
    if "فرار" in name or "مجهول" in name:
        return True
    if identity == "غير معروف":
        return True
    if qual == QUALIFICATION_FLEEING or "هروب" in qual:
        return True
    return False


def _pedestrian_party_labels(parties) -> set[str]:
    labels = set()
    for party in parties or []:
        if not isinstance(party, dict):
            continue
        if _is_pedestrian_party(party):
            label = _clean_party_text(party.get("الطرف"))
            if label:
                labels.add(label)
    return labels


def _non_vehicle_party_labels(parties) -> set[str]:
    """أطراف بلا مركبة في الجدول/التقرير: مشاة وركاب ومرافقون وغير السائقين."""
    labels = set()
    for party in parties or []:
        if not isinstance(party, dict):
            continue
        if _is_non_driver_role(party.get("المشاركة")):
            label = _clean_party_text(party.get("الطرف"))
            if label:
                labels.add(label)
    return labels


def _party_by_label(parties, label: str):
    wanted = _clean_party_text(label)
    for party in parties or []:
        if not isinstance(party, dict):
            continue
        if _clean_party_text(party.get("الطرف")) == wanted:
            return party
    return None


def _deliverable_vehicle_parties(parties, vehicles=None) -> list:
    """أطراف لديهم مركبة قابلة للتسليم (ليسوا مشاة/ركاباً ولا هاربين مجهولين)."""
    out = []
    excluded = _non_vehicle_party_labels(parties)
    for party in parties or []:
        if not isinstance(party, dict):
            continue
        label = _clean_party_text(party.get("الطرف"))
        if not label or label in excluded:
            continue
        if _is_fleeing_unknown_party(party):
            continue
        out.append(party)
    return out


def normalize_driving_qualification(val, role=None):
    if _is_non_driver_role(role):
        return QUALIFICATION_EXEMPT
    if val is None:
        return "مؤهل للقيادة"
    text = str(val).strip()
    if not text or text.lower() in ("none", "nan", "<na>"):
        return "مؤهل للقيادة"
    if text == QUALIFICATION_FLEEING or "هروب" in text:
        return QUALIFICATION_FLEEING
    if text == QUALIFICATION_UNKNOWN:
        return QUALIFICATION_UNKNOWN
    if "لا يُطالب" in text or "لا يطالب" in text or text == QUALIFICATION_EXEMPT:
        # راكب/مشاة فقط يحتفظون بالإعفاء؛ السائق لا يبقى على هذا الخيار
        if role is not None and not _is_non_driver_role(role):
            return "مؤهل للقيادة"
        return QUALIFICATION_EXEMPT
    if "منته" in text and "رخص" in text:
        return QUALIFICATION_EXPIRED
    if text == "غير مؤهل للقيادة" or (text.startswith("غير") and "مؤهل" in text):
        return "غير مؤهل للقيادة"
    if "غير" in text and "مؤهل" in text:
        return "غير مؤهل للقيادة"
    if text in QUALIFICATION_OPTIONS:
        return text
    return "مؤهل للقيادة"

def _sanitize_party_row(row) -> dict:
    item = dict(row) if isinstance(row, dict) else {}
    item["الاسم"] = _clean_party_text(item.get("الاسم", ""))
    item = _normalize_party_identity_row(item)
    item["الطرف"] = _clean_party_text(item.get("الطرف", "")) or str(item.get("الطرف") or "")
    role = _clean_party_text(item.get("المشاركة", ""))
    item["المشاركة"] = role
    health = _clean_party_text(item.get("الحالة", ""))
    item["الحالة"] = health if health else "سليم"
    current_qual = item.get("التأهيل", "")
    # عند الاعتماد: الراكب/المشاة/غير السائق → إعفاء حتى لو فارغ أو «مؤهل للقيادة»
    if _is_non_driver_role(role):
        normalized = QUALIFICATION_EXEMPT
    else:
        normalized = normalize_driving_qualification(current_qual, role=role)
    item["التأهيل"] = normalized
    return item

def _normalize_party_qualification_rows(rows):
    cleaned = []
    changed = False
    for row in rows or []:
        original = dict(row) if isinstance(row, dict) else {}
        item = _sanitize_party_row(original)
        if (
            _clean_party_text(original.get("التأهيل", "")) != item.get("التأهيل", "")
            or _clean_party_text(original.get("الاسم", "")) != item.get("الاسم", "")
            or _first_alias_text(original, _PARTY_ID_ALIASES) != item.get(PARTY_ID_COLUMN, "")
            or (_clean_party_text(original.get("الحالة", "")) or "سليم") != item.get("الحالة", "")
            or _clean_party_text(original.get("المشاركة", "")) != item.get("المشاركة", "")
        ):
            changed = True
        cleaned.append(item)
    return cleaned, changed

def _party_rows_for_liability(rows):
    """أطراف توزيع المسؤولية ومخالفات الرخصة: السائقون فقط (استبعاد راكب/مشاة)."""
    out = []
    for row in rows or []:
        item = _sanitize_party_row(row)
        if _is_non_driver_role(item.get("المشاركة")):
            continue
        out.append(item)
    return out

def _liability_driver_is_registered(item) -> bool:
    """سائق مسجّل للمسؤولية: اسم أو هوية، أو طرف هارب حتى بلا هوية."""
    if not isinstance(item, dict):
        return False
    if _is_fleeing_unknown_party(item):
        return True
    return bool(_clean_party_text(item.get("الاسم")) or _first_alias_text(item, _PARTY_ID_ALIASES))

def _registered_liability_driver_rows(rows=None):
    src = rows if rows is not None else (st.session_state.get("parties") or [])
    return [item for item in _party_rows_for_liability(src) if _liability_driver_is_registered(item)]

def _vehicle_is_registered_fleeing(veh) -> bool:
    """مركبة معلّمة صراحة كهاربة، حتى لو غاب صف السائق."""
    if not isinstance(veh, dict):
        return False
    veh_type = _clean_party_text(veh.get("نوع المركبة"))
    return veh_type == FLEEING_UNKNOWN_VEHICLE_TYPE or "هارب" in veh_type


def _registered_liability_driver_count(rows=None, vehicles=None) -> int:
    """عدد السائقين/المركبات المؤهلين للمسؤولية بعد استبعاد الراكب والمشاة، مع الإبقاء على الطرف الهارب المسجّل."""
    driver_rows = _registered_liability_driver_rows(rows)
    labels = []
    for item in driver_rows:
        lbl = _canonical_party_label(item.get("الطرف")) or f"drv-{len(labels) + 1}"
        if lbl not in labels:
            labels.append(lbl)
    parties = rows if rows is not None else (st.session_state.get("parties") or [])
    vehicles = vehicles if vehicles is not None else (st.session_state.get("vehicles") or [])
    try:
        veh_rows = _filter_report_vehicle_records(parties, vehicles)
    except Exception:
        veh_rows = [v for v in (vehicles or []) if isinstance(v, dict) and not _is_blank_vehicle_row(v)]
    for veh in veh_rows or []:
        if not isinstance(veh, dict):
            continue
        lbl = _canonical_party_label(veh.get("الطرف"))
        if not lbl or lbl in labels:
            continue
        party = _party_by_label(parties, lbl)
        if party and _is_non_driver_role(party.get("المشاركة")):
            continue
        # صف مركبة بلا سائق مسجّل لا يُعد طرفاً ثانياً إلا إذا كانت هاربة صراحة
        if party and _liability_driver_is_registered(party):
            labels.append(lbl)
            continue
        if _vehicle_is_registered_fleeing(veh):
            labels.append(lbl)
    return len(labels)

def _is_single_independent_liability_case(rows=None) -> bool:
    """طرف واحد مستقل: سائق مسؤولية واحد فقط، حتى مع وجود ركاب في المركبة نفسها."""
    return _registered_liability_driver_count(rows) == 1

def _unqualified_driver_parties(rows):
    return [
        item for item in _party_rows_for_liability(rows)
        if item.get("التأهيل") == "غير مؤهل للقيادة"
    ]

def _is_unqualified_driver_party(party) -> bool:
    """سائق فعلي حالته غير مؤهل للقيادة فقط — ليس راكباً/مشاة وليس مؤهلاً."""
    if not party:
        return False
    item = _sanitize_party_row(party)
    role = item.get("المشاركة") or ""
    qual = item.get("التأهيل") or ""
    if _is_non_driver_role(role):
        return False
    if qual == QUALIFICATION_EXEMPT or "لا يُطالب" in str(qual) or "لا يطالب" in str(qual):
        # الإعفاء خاص بغير السائق؛ لا يُعامل كمخالفة رخصة قيادة
        return False
    return qual == "غير مؤهل للقيادة"

def _is_expired_license_driver(party) -> bool:
    """سائق برخصة منتهية فقط — ليس راكباً ولا غير مؤهل."""
    if not party or not isinstance(party, dict):
        return False
    item = _sanitize_party_row(party)
    if _is_non_driver_role(item.get("المشاركة")):
        return False
    return item.get("التأهيل") == QUALIFICATION_EXPIRED


def _is_qualified_driver_party(party) -> bool:
    if not party:
        return False
    item = _sanitize_party_row(party)
    if _is_non_driver_role(item.get("المشاركة")):
        return False
    return item.get("التأهيل") == "مؤهل للقيادة"

def _resolve_party_for_liability_slot(party_title: str, party_index: int = None, parties=None) -> dict:
    """ربط صفة الطرف في التقرير بصف الطرف الفعلي (الاسم/المشاركة/التأهيل) لا برقم مجرد."""
    parties = list(parties if parties is not None else (st.session_state.get("parties") or []))
    title = str(party_title or "").strip()
    # 1) مطابقة بالاسم داخل صفة التقرير
    named_matches = []
    for row in parties:
        item = _sanitize_party_row(row)
        name = (item.get("الاسم") or "").strip()
        if name and name in title:
            named_matches.append(item)
    if len(named_matches) == 1:
        return named_matches[0]
    if len(named_matches) > 1:
        # فضّل السائق غير المؤهل إن وُجد ضمن المطابقات، وإلا أول سائق
        for item in named_matches:
            if _is_unqualified_driver_party(item):
                return item
        for item in named_matches:
            if not _is_non_driver_role(item.get("المشاركة")):
                return item
        return named_matches[0]
    # 2) مطابقة صفة الجلسة التلقائية
    if party_index:
        auto = str(st.session_state.get(f"party_role_title_{party_index}") or "").strip()
        if auto and (auto == title or title in auto or auto in title):
            row = _party_row_for_index(parties, int(party_index))
            if row:
                return _sanitize_party_row(row)
        row = _party_row_for_index(parties, int(party_index))
        if row:
            return _sanitize_party_row(row)
    # 3) احتياطي عبر فهرس 1/2 من عناوين الجلسة
    for idx in (1, 2):
        auto = str(st.session_state.get(f"party_role_title_{idx}") or "").strip()
        p1_in = str(st.session_state.get("p1_title_input") or "").strip()
        p2_sel = str(st.session_state.get("p2_role_select") or "").strip()
        p2_custom = str(st.session_state.get("p2_custom_title") or "").strip()
        candidates = {auto, p1_in if idx == 1 else "", p2_sel if idx == 2 else "", p2_custom if idx == 2 else ""}
        if title and title in candidates:
            row = _party_row_for_index(parties, idx)
            if row:
                return _sanitize_party_row(row)
    return {}

def _reason_line_is_art32_license(raw: str) -> bool:
    text = str(raw or "")
    if re.search(r"المادة\s*\(\s*32\s*\)|جدول\s*المخالفات\s*\(?\s*5\s*/\s*11", text):
        return True
    if "قبل الحصول على رخصة" in text or "غير مؤهل للقيادة" in text:
        return True
    return False


def _reason_line_is_expired_license(raw: str) -> bool:
    """سطر مخالفة الرخصة المنتهية فقط — لا يطابق عدم حمل الرخصة ولا المادة (32)."""
    text = str(raw or "")
    if "صلاحيتها منتهية" in text or QUALIFICATION_EXPIRED in text:
        return True
    if "عدم الحمل" in text or "دون حمل" in text or "حمل الرخصة" in text:
        return False
    return bool(
        re.search(r"المادة\s*\(\s*33\s*\)", text)
        and "جدول" in text
        and re.search(r"\(\s*9\s*\)", text)
    )


def _reason_line_is_speed_excess(raw: str) -> bool:
    text = str(raw or "")
    return "المادة (68)" in text and ("كلم/ساعة" in text or "8/1" in text or "8/2" in text)

def _render_party_role_cards(rows):
    cards = []
    for item in rows or []:
        party = _sanitize_party_row(item)
        label = html.escape(party.get("الطرف") or "طرف")
        name = html.escape(party.get("الاسم") or "—")
        role = party.get("المشاركة") or ""
        qual = party.get("التأهيل") or ""
        if _is_fleeing_unknown_party(party):
            accent = "#b45309"
            glow = "rgba(245,158,11,0.28)"
            body = FLEEING_CARD_BODY
            role_label = "سائق"
        elif _is_pedestrian_party(party) or (
            (_is_non_driver_role(role) or qual == QUALIFICATION_EXEMPT)
            and ("مشاة" in role or "عابر" in role)
        ):
            accent = "#64748b"
            glow = "rgba(100,116,139,0.18)"
            body = PEDESTRIAN_CARD_BODY
            role_label = "مشاة"
        elif _is_non_driver_role(role) or qual == QUALIFICATION_EXEMPT:
            accent = "#64748b"
            glow = "rgba(100,116,139,0.18)"
            body = "💺 راكب | لا يُطالب برخصة قيادة"
            role_label = html.escape(role or "راكب")
        elif qual == QUALIFICATION_EXPIRED:
            accent = "#b45309"
            glow = "rgba(245,158,11,0.28)"
            body = "رخصة منتهية"
            role_label = "سائق"
        elif qual == "غير مؤهل للقيادة":
            accent = "#dc2626"
            glow = "rgba(245,158,11,0.28)"
            body = "⚠️ سائق | غير مؤهل للقيادة"
            role_label = "سائق"
        elif qual == QUALIFICATION_UNKNOWN:
            accent = "#b45309"
            glow = "rgba(245,158,11,0.22)"
            body = "سائق | غير معروف"
            role_label = "سائق"
        else:
            accent = "#0891b2"
            glow = "rgba(14,165,233,0.22)"
            body = "🚗 سائق | مؤهل للقيادة"
            role_label = "سائق"
        cards.append(
            f'<div style="flex:1 1 210px; min-width:200px; max-width:320px; padding:12px 14px; '
            f'border-radius:14px; border:1px solid rgba(148,163,184,0.35); '
            f'background:linear-gradient(145deg, rgba(15,23,42,0.04), rgba(14,165,233,0.10)); '
            f'box-shadow:0 8px 24px {glow}; backdrop-filter:blur(8px);">'
            f'<div style="font-size:11px; color:#64748b; font-weight:700; margin-bottom:4px;">{label} · {role_label}</div>'
            f'<div style="font-size:13px; font-weight:800; color:{accent}; line-height:1.45;">{body}</div>'
            f'<div style="font-size:11px; color:#475569; margin-top:6px;">{name}</div>'
            f"</div>"
        )
    if not cards:
        return
    st.markdown(
        '<div style="display:flex; flex-wrap:wrap; gap:12px; margin:10px 0 6px 0; '
        'padding:12px; border-radius:16px; '
        'background:linear-gradient(120deg, rgba(14,165,233,0.08), rgba(37,99,235,0.06)); '
        'border:1px solid rgba(59,130,246,0.18);">'
        + "".join(cards)
        + "</div>",
        unsafe_allow_html=True,
    )

def _party_qualification_cell_html(role, qual) -> str:
    normalized = normalize_driving_qualification(qual, role=role)
    role_txt = _clean_party_text(role)
    raw_qual = _clean_party_text(qual)
    if (
        normalized == QUALIFICATION_FLEEING
        or "هروب" in raw_qual
        or ("فرار" in raw_qual)
    ):
        return (
            '<span style="display:inline-block; padding:2px 10px; border-radius:4px; '
            'background:#fff7ed; color:#b45309; border:1px solid #fdba74; '
            f'font-size:11px; font-weight:700;">{FLEEING_CARD_BODY}</span>'
        )
    if _is_non_driver_role(role) or normalized == QUALIFICATION_EXEMPT:
        # المشاة نصاً معتمداً؛ الراكب كما كان
        if "مشاة" in role_txt or "عابر" in role_txt:
            badge_txt = PEDESTRIAN_CARD_BODY
        else:
            badge_txt = "— لا يُطالب برخصة (راكب) —"
        return (
            '<span style="display:inline-block; padding:2px 10px; border-radius:4px; '
            'background:#f1f5f9; color:#475569; border:1px dashed #94a3b8; '
            f'font-size:11px; font-weight:600;">{badge_txt}</span>'
        )
    if normalized == QUALIFICATION_EXPIRED:
        return (
            '<span style="display:inline-block; padding:2px 10px; border-radius:4px; '
            'background:#fff7ed; color:#9a3412; border:1px solid #fdba74; '
            'font-size:11px; font-weight:700;">رخصة منتهية</span>'
        )
    if normalized == "غير مؤهل للقيادة":
        return (
            '<span style="display:inline-block; padding:2px 10px; border-radius:4px; '
            'background:#fff7ed; color:#c2410c; border:1px solid #fdba74; '
            'font-size:11px; font-weight:700;">⚠️ غير مؤهل للقيادة</span>'
        )
    if normalized == QUALIFICATION_UNKNOWN:
        return (
            '<span style="display:inline-block; padding:2px 10px; border-radius:4px; '
            'background:#fff7ed; color:#b45309; border:1px solid #fdba74; '
            'font-size:11px; font-weight:700;">غير معروف</span>'
        )
    return (
        '<span style="display:inline-block; padding:2px 10px; border-radius:4px; '
        'background:#ecfeff; color:#0e7490; border:1px solid #67e8f9; '
        'font-size:11px; font-weight:700;">✅ مؤهل للقيادة</span>'
    )


def _blank_vehicle_row_for_label(label: str) -> dict:
    return {
        "الطرف": label,
        "نوع المركبة": "",
        "رقم اللوحة": "",
        "الرقم التسلسلي": "",
        "نوع الترخيص": "",
        "التأمين": "",
        "ملكية المركبة": OWNERSHIP_DRIVER_IS_OWNER,
    }


def _normalize_vehicle_ownership(value) -> str:
    text = str(value or "").strip()
    if text == OWNERSHIP_DRIVER_NOT_OWNER or "غير المالك" in text:
        return OWNERSHIP_DRIVER_NOT_OWNER
    return OWNERSHIP_DRIVER_IS_OWNER


def _vehicle_is_uninsured(veh) -> bool:
    if not isinstance(veh, dict):
        return False
    ins = str(veh.get("التأمين") or "").strip()
    return any(token in ins for token in ("غير مؤمن", "غير مؤمنة", "منته"))


def _vehicle_driver_is_owner(veh) -> bool:
    if not isinstance(veh, dict):
        return True
    return _normalize_vehicle_ownership(veh.get("ملكية المركبة")) == OWNERSHIP_DRIVER_IS_OWNER


def _actual_liability_driver_rows(parties=None) -> list:
    """السائقون الفعليون بترتيب الجدول، مع استبعاد الراكب والمشاة."""
    src = parties if parties is not None else (st.session_state.get("parties") or [])
    out = []
    for row in src or []:
        if not isinstance(row, dict):
            continue
        item = _sanitize_party_row(row)
        if _is_non_driver_role(item.get("المشاركة")):
            continue
        out.append(item)
    return out


def _vehicle_for_liability_slot(party_index: int):
    """مركبة الفتحة حسب ترتيب السائق الفعلي، لا حسب تسمية «الطرف الثاني» في الجدول."""
    try:
        idx = int(party_index or 0)
    except (TypeError, ValueError):
        idx = 0
    vehicles = [v for v in (st.session_state.get("vehicles") or []) if isinstance(v, dict)]
    if idx <= 0:
        return {}
    drivers = _actual_liability_driver_rows()
    want = ""
    if idx - 1 < len(drivers):
        driver = drivers[idx - 1]
        want = _canonical_party_label(driver.get("الطرف")) or str(driver.get("الطرف") or "").strip()
    if want:
        for veh in vehicles:
            label = _canonical_party_label(veh.get("الطرف")) or str(veh.get("الطرف") or "").strip()
            if label == want:
                return veh
    ordered = []
    for driver in drivers:
        label = _canonical_party_label(driver.get("الطرف")) or str(driver.get("الطرف") or "").strip()
        match = None
        if label:
            for veh in vehicles:
                veh_label = _canonical_party_label(veh.get("الطرف")) or str(veh.get("الطرف") or "").strip()
                if veh_label == label:
                    match = veh
                    break
        if match is not None:
            ordered.append(match)
    if idx - 1 < len(ordered):
        return ordered[idx - 1]
    return {}


def _ownership_entry_for_vehicle(veh, party_index: int = 0) -> dict:
    saved = st.session_state.get(PERSISTED_VEHICLE_OWNERSHIP)
    if not isinstance(saved, dict):
        saved = {}
    label = ""
    if isinstance(veh, dict):
        label = _canonical_party_label(veh.get("الطرف")) or str(veh.get("الطرف") or "").strip()
    if not label and party_index:
        label = _PARTY_LABELS.get(int(party_index), f"الطرف {int(party_index)}")
    entry = dict(saved.get(label) or {}) if label else {}
    ownership = _normalize_vehicle_ownership(
        (veh or {}).get("ملكية المركبة") if isinstance(veh, dict) else entry.get("ownership")
    )
    auth = str(entry.get("authorization") or OWNER_AUTH_NONE).strip()
    if auth not in OWNER_AUTH_OPTIONS:
        auth = OWNER_AUTH_NONE
    return {
        "ownership": ownership,
        "owner_name": str(entry.get("owner_name") or "").strip(),
        "owner_id": str(entry.get("owner_id") or "").strip(),
        "authorization": auth,
        "label": label,
    }


def _remember_vehicle_ownership_rows(vehicles) -> None:
    saved = dict(st.session_state.get(PERSISTED_VEHICLE_OWNERSHIP) or {})
    if not isinstance(saved, dict):
        saved = {}
    for index, veh in enumerate(vehicles or [], start=1):
        if not isinstance(veh, dict):
            continue
        label = _canonical_party_label(veh.get("الطرف")) or _PARTY_LABELS.get(index, f"الطرف {index}")
        if not label:
            continue
        prev = dict(saved.get(label) or {})
        ownership = _normalize_vehicle_ownership(veh.get("ملكية المركبة") or prev.get("ownership"))
        veh["ملكية المركبة"] = ownership
        if ownership == OWNERSHIP_DRIVER_IS_OWNER:
            saved[label] = {
                "ownership": ownership,
                "owner_name": "",
                "owner_id": "",
                "authorization": OWNER_AUTH_NONE,
            }
            continue
        saved[label] = {
            "ownership": ownership,
            "owner_name": str(prev.get("owner_name") or "").strip(),
            "owner_id": str(prev.get("owner_id") or "").strip(),
            "authorization": (
                prev.get("authorization")
                if prev.get("authorization") in OWNER_AUTH_OPTIONS
                else OWNER_AUTH_NONE
            ),
        }
    st.session_state[PERSISTED_VEHICLE_OWNERSHIP] = saved


def _reason_line_is_insurance_8c(raw: str) -> bool:
    text = str(raw or "")
    if "حكم ملكية وتأمين المركبة" in text:
        return True
    if "بصفته مالكاً للمركبة" in text:
        return True
    if "عدم وجود تأمين سارٍ" in text:
        return True
    # المادة (8/ج) مخصّصة للتأمين؛ أي إسناد لها يُعامل كبند تأمين
    if re.search(r"المادة\s*\(\s*8\s*/\s*ج\s*\)|(?<!\d)8/ج(?!\d)", text):
        return True
    return False


def _insurance_owner_solidarity_text(party_index: int, *, unqualified: bool = False) -> str:
    veh = _vehicle_for_liability_slot(party_index)
    if not _vehicle_is_uninsured(veh) or _vehicle_driver_is_owner(veh):
        return ""
    entry = _ownership_entry_for_vehicle(veh, party_index)
    ordinal = _VEHICLE_ORDINALS_AR.get(int(party_index) or 1, str(party_index))
    owner_name = str(entry.get("owner_name") or "").strip()
    owner_bit = f" {owner_name}" if owner_name else ""
    art77 = (
        " ومع الإشارة للمادة (77) والفقرة (77/2) إذا كان السائق غير مؤهل للقيادة بدون رخصة"
        if unqualified
        else ""
    )
    return (
        f"حكم ملكية وتأمين المركبة {ordinal}: حيث إن قائد المركبة ليس مالكاً لها والمركبة غير مؤمّنة وقت الحادث، "
        f"فتثبت مخالفة عدم وجود تأمين سارٍ للمركبة على مالك المركبة{owner_bit} بموجب المادة (8/ج) من نظام المرور "
        "التي تنص على: ( يلزم كل مالك مركبة بالتأمين على مركبته، وتحدد اللائحة الأحكام المنظمة لذلك ) "
        "والفقرة (3) من جدول المخالفات رقم (1) الملحق بالنظام، مع قيام مسؤولية وتضامن مالك المركبة مع سائقها "
        "فيما يترتب على الحادث من التزامات وحقوق استناداً للمادة (17) والفقرة (1/17) من اللائحة التنفيذية لنظام المرور"
        f"{art77}، وفق ما تقرره المحكمة المختصة."
    )


def _vehicles_excluding_pedestrians(parties, vehicles) -> list:
    """استبعاد صفوف مركبات المشاة/الركاب/المرافقين والصفوف الفارغة من الجدول والتقرير."""
    excluded = _non_vehicle_party_labels(parties)
    out = []
    for veh in vehicles or []:
        if not isinstance(veh, dict):
            continue
        label = _clean_party_text(veh.get("الطرف"))
        if label and label in excluded:
            continue
        if _is_blank_vehicle_row(veh):
            continue
        out.append(dict(veh))
    return out


def _align_vehicles_to_non_pedestrian_parties(parties, vehicles, *, respect_deletions: bool = True) -> list:
    # _v3_passenger_driver_remap_ok
    norm_parties = _normalize_party_labels_list(parties)
    excluded = {_canonical_party_label(x) for x in _non_vehicle_party_labels(norm_parties) if _clean_party_text(x)}
    deleted = _prune_deleted_vehicle_labels(norm_parties) if respect_deletions else set()
    driver_labels = []
    for p in norm_parties:
        lbl = _canonical_party_label(p.get("الطرف"))
        if lbl and lbl not in excluded and lbl not in driver_labels:
            driver_labels.append(lbl)
    valid_vehs = [v for v in (vehicles or []) if isinstance(v, dict)]
    by_label, unmatched = {}, []
    for veh in valid_vehs:
        raw_lbl = _clean_party_text(veh.get("الطرف"))
        c_lbl = _canonical_party_label(raw_lbl) if raw_lbl else ""
        if c_lbl and c_lbl in driver_labels:
            if c_lbl not in by_label or (_is_blank_vehicle_row(by_label[c_lbl]) and not _is_blank_vehicle_row(veh)):
                by_label[c_lbl] = dict(veh)
            elif not _is_blank_vehicle_row(veh):
                unmatched.append((c_lbl, dict(veh)))
        elif not _is_blank_vehicle_row(veh):
            # لا تحذف مركبة معبأة فعلياً إذا كتب المستخدم (الطرف الثاني) وكان الطرف الثاني راكباً والسائق الفعلي هو الطرف الثالث
            unmatched.append((c_lbl, dict(veh)))
        elif not c_lbl:
            unmatched.append((c_lbl, dict(veh)))
    rem_drivers = [lbl for lbl in driver_labels if lbl not in by_label]
    extra_vehs = []
    for c_lbl, v_copy in unmatched:
        has_data = not _is_blank_vehicle_row(v_copy)
        if not has_data and not c_lbl:
            continue
        if rem_drivers:
            t_lbl = rem_drivers.pop(0)
            v_copy["الطرف"] = t_lbl
            by_label[t_lbl] = v_copy
        elif has_data and (c_lbl not in excluded) and (bool(c_lbl) or len(valid_vehs) > len(norm_parties)):
            nxt = len(driver_labels) + len(extra_vehs) + 1
            e_lbl = c_lbl or _PARTY_LABELS.get(nxt, f"الطرف {nxt}")
            while e_lbl in driver_labels or e_lbl in excluded or any(ev.get("الطرف") == e_lbl for ev in extra_vehs):
                nxt += 1
                e_lbl = _PARTY_LABELS.get(nxt, f"الطرف {nxt}")
            v_copy["الطرف"] = e_lbl
            deleted.discard(e_lbl)
            extra_vehs.append(v_copy)
    aligned, del_changed = [], False
    for lbl in driver_labels:
        if lbl in by_label:
            if lbl in deleted:
                deleted.discard(lbl)
                del_changed = True
            row = dict(by_label[lbl])
            row["الطرف"] = lbl
            aligned.append(row)
        elif respect_deletions and lbl in deleted:
            continue
        else:
            aligned.append(_blank_vehicle_row_for_label(lbl))
    if del_changed or extra_vehs:
        _set_deleted_vehicle_labels(deleted)
    aligned.extend(extra_vehs)
    return aligned


def _filter_report_vehicle_records(parties, vehicles) -> list:
    """سجلات مركبات التقرير: سائقون فقط + صفوف ذات بيانات أساسية غير فارغة."""
    aligned = _align_vehicles_to_non_pedestrian_parties(parties, vehicles, respect_deletions=True)
    return [row for row in aligned if not _is_blank_vehicle_row(row)]


def _apply_fleeing_unknown_fill(party_index: int = 1) -> None:
    """تعبئة سريعة لطرف ومركبته كسائق/مركبة مجهولة هاربة."""
    try:
        idx = int(party_index or 1)
    except (TypeError, ValueError):
        idx = 1
    idx = max(1, idx)
    label = _PARTY_LABELS.get(idx, f"الطرف {idx}")
    parties = [dict(p) for p in (st.session_state.get("parties") or []) if isinstance(p, dict)]
    if not parties:
        parties = _blank_parties()
    # وسّع القائمة إن لزم
    while len(parties) < idx:
        n = len(parties) + 1
        parties.append({
            "الطرف": _PARTY_LABELS.get(n, f"الطرف {n}"),
            "الاسم": "",
            "الهوية / الإقامة": "",
            "الهوية": "",
            "المشاركة": "سائق",
            "الحالة": "سليم",
            "التأهيل": "مؤهل للقيادة",
        })
    target = None
    target_i = None
    for i, party in enumerate(parties):
        if _clean_party_text(party.get("الطرف")) == label or i == idx - 1:
            target = party
            target_i = i
            break
    if target is None:
        target = {
            "الطرف": label,
            "الاسم": "",
            "الهوية / الإقامة": "",
            "الهوية": "",
            "المشاركة": "سائق",
            "الحالة": "سليم",
            "التأهيل": "مؤهل للقيادة",
        }
        parties.append(target)
        target_i = len(parties) - 1
    target["الطرف"] = label
    target["الاسم"] = FLEEING_UNKNOWN_NAME
    target["الهوية / الإقامة"] = "غير معروف"
    target["الهوية"] = "غير معروف"
    target["المشاركة"] = "سائق"
    target["الحالة"] = "غير معروف"
    target["التأهيل"] = QUALIFICATION_FLEEING
    parties[target_i] = _sanitize_party_row(target)
    st.session_state.parties = parties
    st.session_state.p1_parties_records = _clone_page1_value(parties)

    vehicles = _align_vehicles_to_non_pedestrian_parties(
        parties,
        st.session_state.get("vehicles") or [],
    )
    found = False
    for veh in vehicles:
        if _clean_party_text(veh.get("الطرف")) == label:
            veh["نوع المركبة"] = FLEEING_UNKNOWN_VEHICLE_TYPE
            veh["رقم اللوحة"] = "غير معروف"
            veh["الرقم التسلسلي"] = "غير معروف"
            veh["نوع الترخيص"] = "غير معروف"
            veh["التأمين"] = "غير معروف"
            veh["ملكية المركبة"] = OWNERSHIP_DRIVER_IS_OWNER
            found = True
            break
    if not found:
        vehicles.append({
            "الطرف": label,
            "نوع المركبة": FLEEING_UNKNOWN_VEHICLE_TYPE,
            "رقم اللوحة": "غير معروف",
            "الرقم التسلسلي": "غير معروف",
            "نوع الترخيص": "غير معروف",
            "التأمين": "غير معروف",
            "ملكية المركبة": OWNERSHIP_DRIVER_IS_OWNER,
        })
    st.session_state.vehicles = vehicles
    st.session_state.p1_vehicles_records = _clone_page1_value(vehicles)
    try:
        _remember_vehicle_ownership_rows(vehicles)
    except Exception:
        pass
    # أعد تركيب محرري الجداول
    st.session_state.pop("p1_parties_editor", None)
    st.session_state.pop("p1_vehicles_editor", None)
    try:
        refresh_party_role_titles(parties=parties, vehicles=vehicles, force=True)
    except Exception:
        pass
    try:
        _mirror_page1_fields()
    except Exception:
        pass
    try:
        sync_page1_to_vault(extra_keys=list(PAGE1_EXTRA_SYNC_KEYS), write_disk=True)
    except Exception:
        pass


def _filter_actions_options_for_case(option_keys):
    """أخفِ خيارات تسليم المركبة إن لم تبقَ أطراف قابلة للتسليم (مشاة/هارب)."""
    parties = st.session_state.get("parties") or []
    vehicles = st.session_state.get("vehicles") or []
    deliverable = _deliverable_vehicle_parties(parties, vehicles)
    out = []
    for key in option_keys:
        num = _action_key_number(key)
        if num in VEHICLE_DELIVERY_ACTION_NUMBERS and not deliverable:
            continue
        out.append(key)
    return out

def _plain_text_len_for_autofit(value) -> int:
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    try:
        text = html.unescape(text)
    except Exception:
        pass
    return len(re.sub(r"\s+", " ", text).strip())


def build_final_actions_html(raw_text: str) -> str:
    """بنود الإجراءات: كل بند في <div class=\"action-item\"> مستقل لـ A4."""
    items = []
    for line in str(raw_text or "").splitlines():
        clean = line.strip()
        if not clean:
            continue
        items.append(f'<div class="action-item">{html.escape(clean)}</div>')
    return "".join(items)

def _estimate_a4_autofit_base_font_px(
    *,
    results_text: str = "",
    how_text: str = "",
    liability_html: str = "",
    actions_html: str = "",
    rights_text: str = "",
) -> float:
    """حساب أولي لحجم خط محتوى A4 قبل تشغيل JS auto-fit."""
    results_n = _plain_text_len_for_autofit(results_text)
    how_n = _plain_text_len_for_autofit(how_text)
    liability_n = _plain_text_len_for_autofit(liability_html)
    actions_n = _plain_text_len_for_autofit(actions_html)
    rights_n = _plain_text_len_for_autofit(rights_text)
    score = results_n + how_n + (liability_n * 1.35) + (actions_n * 1.25) + rights_n
    # أرضية موحدة مع Auto-Fit: لا أقل من 10.5px ولا أعلى من 13.5 للصناديق المشتركة
    if liability_n >= 2200 or actions_n >= 1100 or score >= 5000:
        return 10.5
    if liability_n >= 1400 or actions_n >= 700 or score >= 3200:
        return 11.5
    if liability_n >= 900 or score >= 2000:
        return 12.5
    return 13.5

def _page1_cell(value):
    if value is None:
        return ""
    try:
        missing = pd.isna(value)
        if bool(missing) and getattr(missing, "shape", None) is None:
            return ""
    except (TypeError, ValueError):
        pass
    if isinstance(value, str):
        text = value.strip()
    else:
        text = str(value).strip()
    if text.lower() in ("none", "nan", "<na>"):
        return ""
    return text

def inject_rtl_tab_for_data_editors():
    """عكس اتجاه زر Tab داخل جداول st.data_editor ليتحرك من اليمين إلى اليسار (RTL)."""
    components.html(
        """
        <script>
        (function () {
            const parentWin = window.parent;
            if (!parentWin || !parentWin.document) return;
            // إخفاء الحاوية الوهمية للمكون حتى لا تضيف أي فراغ في الصفحة أو الطباعة
            if (window.frameElement) {
                const container = window.frameElement.closest('[data-testid="stElementContainer"], .element-container');
                if (container) {
                    container.style.cssText = "height:0!important;min-height:0!important;margin:0!important;padding:0!important;overflow:hidden!important;";
                }
            }
            // إزالة أي مستمع سابق لمنع التكرار عند تحديث Streamlit
            if (parentWin.__bayyinahRtlTabHandler) {
                parentWin.removeEventListener("keydown", parentWin.__bayyinahRtlTabHandler, true);
            }
            function isInsideDataEditor(el) {
                if (!el || typeof el.closest !== "function") return false;
                return Boolean(
                    el.closest('[data-testid="stDataFrame"]') ||
                    el.closest('.stDataFrame') ||
                    el.closest('#portal') ||
                    el.closest('[class*="gdg-"]') ||
                    el.closest('.dvn-scroller')
                );
            }
            function rtlTabHandler(e) {
                if (e.key !== "Tab" || e.__rtlTabFlipped) return;
                const activeEl = parentWin.document.activeElement;
                if (!isInsideDataEditor(e.target) && !isInsideDataEditor(activeEl)) {
                    return;
                }
                e.__rtlTabFlipped = true;
                const invertedShift = !e.shiftKey;
                try {
                    Object.defineProperty(e, "shiftKey", {
                        get: function () { return invertedShift; },
                        configurable: true
                    });
                    if (typeof e.getModifierState === "function") {
                        const origGetMod = e.getModifierState.bind(e);
                        Object.defineProperty(e, "getModifierState", {
                            value: function (keyArg) {
                                if (keyArg === "Shift") return invertedShift;
                                return origGetMod(keyArg);
                            },
                            configurable: true
                        });
                    }
                } catch (err) {
                    console.warn("RTL Tab override warning:", err);
                }
            }
            if (parentWin.__bayyinahCommitCellHandler) {
                parentWin.removeEventListener("pointerdown", parentWin.__bayyinahCommitCellHandler, true);
            }
            function commitOpenCellBeforeSubmit(e) {
                try {
                    const t = e.target;
                    if (!t || typeof t.closest !== "function") return;
                    if (isInsideDataEditor(t)) return;
                    const isActionBtn = Boolean(
                        t.closest('[data-testid="stFormSubmitButton"]') ||
                        t.closest('button') ||
                        t.closest('[role="radiogroup"]')
                    );
                    if (!isActionBtn) return;
                    const activeEl = parentWin.document.activeElement;
                    if (activeEl && (activeEl.tagName === "TEXTAREA" || activeEl.tagName === "INPUT") && isInsideDataEditor(activeEl)) {
                        activeEl.dispatchEvent(new parentWin.KeyboardEvent("keydown", {
                            key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true
                        }));
                    }
                } catch (err) {}
            }
            parentWin.__bayyinahCommitCellHandler = commitOpenCellBeforeSubmit;
            parentWin.addEventListener("pointerdown", commitOpenCellBeforeSubmit, true);
            parentWin.__bayyinahRtlTabHandler = rtlTabHandler;
            parentWin.addEventListener("keydown", rtlTabHandler, true);
            function scrollEditorsToRtlStart() {
                parentWin.document.querySelectorAll('[data-testid="stDataEditor"] .dvn-scroller, [data-testid="stDataFrame"] .dvn-scroller').forEach(function (scroller) {
                    if (scroller.scrollWidth > scroller.clientWidth + 8) {
                        scroller.scrollLeft = scroller.scrollWidth;
                    }
                });
            }
            parentWin.setTimeout(scrollEditorsToRtlStart, 250);
            parentWin.setTimeout(scrollEditorsToRtlStart, 900);
        })();
        </script>
        """,
        height=0,
        width=0,
    )

def _frame_records(frame):
    rows = []
    for row in frame.to_dict("records"):
        clean = {}
        for key, value in row.items():
            key_text = str(key)
            if key_text in (PARTY_ID_COLUMN, "الهوية", VEHICLE_SERIAL_COLUMN) or key_text in _PARTY_ID_ALIASES or key_text in _VEHICLE_SERIAL_ALIASES:
                clean[key_text] = _clean_id_or_serial_text(value)
            elif value is None or (isinstance(value, float) and math.isnan(value)):
                clean[key_text] = ""
            else:
                clean[key_text] = str(value)
        rows.append(clean)
    return rows

def _records_from_dynamic_parties(vault):
    rows = []
    for i in range(1, 11):
        name = str(vault.get(f"p1_party_name_{i}") or "")
        id_no = str(vault.get(f"p1_party_id_{i}") or "")
        role = str(vault.get(f"p1_party_role_{i}") or "")
        health = str(vault.get(f"p1_party_health_{i}") or "")
        qual = str(vault.get(f"p1_party_qual_{i}") or "")
        meaningful = any((
            name.strip(),
            id_no.strip(),
            role.strip() and role != "سائق",
            health.strip() and health != "سليم",
            qual.strip() and qual not in (
                "مؤهل (رخصة سارية)",
                "مؤهل للقيادة",
                QUALIFICATION_EXPIRED,
                QUALIFICATION_EXEMPT,
                QUALIFICATION_FLEEING,
                QUALIFICATION_UNKNOWN,
                "➖ لا يُطالب برخصة",
            ),
        ))
        if meaningful:
            rows.append(_sanitize_party_row({
                "الطرف": _PARTY_LABELS.get(i, f"الطرف {i}"),
                "الاسم": name,
                "الهوية / الإقامة": _clean_id_or_serial_text(id_no),
                "الهوية": _clean_id_or_serial_text(id_no),
                "المشاركة": role,
                "الحالة": health,
                "التأهيل": qual,
            }))
    return rows

def _records_from_dynamic_vehicles(vault):
    rows = []
    for i in range(1, 11):
        veh_type = str(vault.get(f"p1_veh_type_{i}") or "")
        plate = str(vault.get(f"p1_veh_plate_{i}") or "")
        serial = str(vault.get(f"p1_veh_serial_{i}") or "")
        reg = str(vault.get(f"p1_veh_reg_{i}") or "")
        ins = str(vault.get(f"p1_veh_ins_{i}") or "")
        ownership = _normalize_vehicle_ownership(vault.get(f"p1_veh_own_{i}") or OWNERSHIP_DRIVER_IS_OWNER)
        meaningful = any((
            veh_type.strip(),
            plate.strip(),
            serial.strip(),
            reg.strip() and reg != "خصوصي",
            ins.strip() and ins != "ساري",
            ownership != OWNERSHIP_DRIVER_IS_OWNER,
        ))
        if meaningful:
            rows.append({
                "الطرف": _PARTY_LABELS.get(i, f"الطرف {i}"),
                "نوع المركبة": veh_type,
                "رقم اللوحة": plate,
                "الرقم التسلسلي": _clean_id_or_serial_text(serial),
                "نوع الترخيص": reg,
                "التأمين": ins,
                "ملكية المركبة": ownership,
            })
    return rows

_HIJRI_TIME_VALUE_KEYS = frozenset({
    "hijri_date",
    "hijri_manual_date",
    "p1_acc_date",
    "p1_acc_time",
})
_WIDGET_CONTROL_EXACT = frozenset({
    "_sidebar_save_perm_settings",
    "_dept_logout_btn",
    "_remove_aerial_sketch",
    "_top_cmd_save",
    "_top_cmd_print_build",
    "_top_cmd_reset",
    "btn_ins_art_p1",
    "btn_ins_art_p2",
    "taaddi_mode_auto",
    "flee_unknown_party1_btn",
    "restore_auto_liability_ratio",
    "procedures_save_btn",
    "procedures_restore_btn",
    "p1_parties_editor",
    "p1_vehicles_editor",
    "video_bulk_files",
    "mobile_gallery_uploader",
})
_WIDGET_CONTROL_PREFIXES = (
    "FormSubmitter",
    "law_remove_",
    "restore_auto_",
    "clear_text_",
    "regen_full_narrative_",
    "del_photo_",
    "clip_file_",
    "mobile_gallery_uploader",
    "video_bulk_files",
    "camera_input_",
    "procedures_save_",
    "procedures_restore_",
    "_top_cmd_",
    "_sidebar_save",
    "_bw_",
    "_bfu_",
    "_bclear_",
    "_bde_",
)
_PICKER_SUBKEY_SUFFIXES = (
    "_btn_today",
    "_btn_clear",
    "_sel_month_ui",
    "_sel_year_ui",
    "_manual_in",
    "_now_btn",
    "_clr_btn",
    "_apply_btn",
    "_sync_parts",
    "_pending_manual",
)


def _is_picker_subkey(key: str) -> bool:
    """أي مفتاح فرعي لمنتقي الهجري/الوقت عدا القيمة النصية النهائية."""
    name = str(key or "")
    if not name or name in _HIJRI_TIME_VALUE_KEYS:
        return False
    if name.startswith("hijri_date_") or name.startswith("p1_acc_time_"):
        return True
    if name.endswith(_PICKER_SUBKEY_SUFFIXES):
        return True
    tail = name.rsplit("_d_", 1)
    if len(tail) == 2 and tail[1].isdigit():
        return True
    if name.endswith(("_lux_y", "_lux_m", "_lux_d")):
        return True
    return False


def _is_widget_control_key(key: str) -> bool:
    """مفاتيح أزرار/رفع/كاميرا/جداول/تقويم — لا يجوز إسنادها في session_state أبداً."""
    name = str(key or "")
    if not name:
        return False
    if name in _HIJRI_TIME_VALUE_KEYS or name.startswith("_persisted_"):
        return False
    if name in _WIDGET_CONTROL_EXACT:
        return True
    if name.startswith(_WIDGET_CONTROL_PREFIXES):
        return True
    if _is_picker_subkey(name):
        return True
    low = name.lower()
    if name.endswith("_editor") or "data_editor" in low:
        return True
    markers = (
        "_btn", "btn", "button", "uploader", "download",
        "formsubmitter", "camera", "data_editor", "file_uploader", "camera_input",
    )
    return any(token in low for token in markers)


def _is_assignable_data_key(key: str) -> bool:
    """يُسمح بالإسناد الجماعي فقط لمفاتيح الظل أو القائمة البيضاء الصريحة."""
    name = str(key or "")
    if not name or _is_widget_control_key(name):
        return False
    if name.startswith("_persisted_"):
        return True
    data_keys = globals().get("EXPLICIT_DATA_KEYS")
    if isinstance(data_keys, (set, frozenset)):
        return name in data_keys
    return False


def _assign_session_if_allowed(key: str, value) -> bool:
    """إسناد محمي: القائمة البيضاء فقط. try/except لا يكفي وحده لأن Streamlit يرمي الخطأ لاحقاً عند st.button."""
    name = str(key or "")
    if not name or not _is_assignable_data_key(name):
        return False
    try:
        st.session_state[name] = value
        return True
    except Exception:
        return False


def _filter_loaded_mapping(data):
    """احذف مفاتيح الأزرار/الأدوات المتسربة من سجل محفوظ قبل أي كتابة في الجلسة."""
    if not isinstance(data, dict):
        return {}
    out = {}
    for raw_key, value in data.items():
        key = str(raw_key)
        if key == "page1_data" and isinstance(value, dict):
            out[key] = _filter_loaded_mapping(value)
            continue
        if _is_assignable_data_key(key):
            out[key] = value
    return out


def _path_mtime(path) -> float:
    try:
        target = Path(path)
        if target.exists():
            return float(target.stat().st_mtime)
    except Exception:
        pass
    return 0.0


def _page1_restore_mtimes() -> tuple[float, float, float]:
    pickle_mtime = 0.0
    try:
        import bayyinah_persistence as _bp_mtime
        pickle_mtime = float(_bp_mtime.workspace_store_mtime())
    except Exception:
        pickle_mtime = 0.0
    return pickle_mtime, _path_mtime(get_p1_autosave_path()), _path_mtime(get_draft_file_path())


def _page1_draft_wins_core_restore() -> bool:
    pickle_mtime, p1_mtime, manual_mtime = _page1_restore_mtimes()
    return p1_mtime > 0 and p1_mtime > pickle_mtime and p1_mtime >= manual_mtime


def _apply_page1_core_fields_from_mapping(source: dict, loaded_keys=None) -> None:
    """طبّق الحقول الأساسية من مصدر أحدث حتى لو وُجدت قيمة قديمة في الجلسة."""
    if not isinstance(source, dict):
        return
    keys = (
        "hijri_date",
        "p1_acc_date",
        "p1_acc_time",
        "p1_acc_weather",
        "p1_acc_weather_choice",
        "p1_acc_injuries",
        "p1_acc_deaths",
        "p1_acc_location",
        SAVED_ACC_LOCATION,
        "acc_loc_value",
    )
    allowed = set(loaded_keys) if loaded_keys is not None else None
    for key in keys:
        if allowed is not None and key not in allowed:
            continue
        if key not in source:
            continue
        value = source.get(key)
        if key in ("p1_acc_injuries", "p1_acc_deaths"):
            try:
                value = max(0, int(value or 0))
            except (TypeError, ValueError):
                value = 0
        if key == "p1_acc_location" or key == SAVED_ACC_LOCATION:
            loc = str(value or "").strip()
            if loc:
                _assign_session_if_allowed(SAVED_ACC_LOCATION, loc)
                _assign_session_if_allowed("acc_loc_value", loc)
                try:
                    st.session_state["p1_acc_location"] = loc
                except Exception:
                    pass
            continue
        if _is_assignable_data_key(key):
            _assign_session_if_allowed(key, _clone_page1_value(value))
        elif key in ("hijri_date", "p1_acc_date", "p1_acc_time", "p1_acc_weather", "p1_acc_injuries", "p1_acc_deaths"):
            try:
                st.session_state[key] = _clone_page1_value(value)
            except Exception:
                pass
    weather = source.get("p1_acc_weather_choice", source.get("p1_acc_weather"))
    if weather not in ("", None) and _is_assignable_data_key("p1_acc_weather_choice"):
        _assign_session_if_allowed("p1_acc_weather_choice", weather)
        _assign_session_if_allowed("p1_acc_weather", weather)


def init_and_restore_page1_state():
    if "_p1_vault" not in st.session_state:
        loaded_draft = {}
        p1_path = get_p1_autosave_path()
        if p1_path.exists():
            try:
                loaded_draft = json.loads(p1_path.read_text(encoding="utf-8"))
            except Exception:
                loaded_draft = {}
        if not isinstance(loaded_draft, dict):
            loaded_draft = {}
        loaded_draft = _filter_loaded_mapping(loaded_draft)
        st.session_state["_p1_loaded_keys"] = set(loaded_draft)
        st.session_state["_p1_vault"] = {**ALL_PAGE1_DEFAULTS, **loaded_draft}
    if st.session_state.get("_p1_pending_load") is not None:
        pending = st.session_state.pop("_p1_pending_load")
        if isinstance(pending, dict):
            pending = _filter_loaded_mapping(pending)
            st.session_state["_p1_loaded_keys"] = set(pending)
            for key, value in pending.items():
                if key in SIDEBAR_SESSION_KEYS or not _is_assignable_data_key(key):
                    continue
                try:
                    cloned = _clone_page1_value(value)
                except Exception:
                    continue
                if "_p1_vault" not in st.session_state:
                    st.session_state["_p1_vault"] = dict(ALL_PAGE1_DEFAULTS)
                st.session_state["_p1_vault"][key] = cloned
                # رقم/موقع/سبب → saved_acc_* فقط؛ لا تستبدل مفتاح ودجت موجود
                if key in WIDGET_TO_SAVED_ACC:
                    _assign_session_if_allowed(WIDGET_TO_SAVED_ACC[key], cloned)
                    if key not in st.session_state:
                        _assign_session_if_allowed(key, _clone_page1_value(cloned))
                    continue
                if key not in st.session_state:
                    _assign_session_if_allowed(key, _clone_page1_value(cloned))
    for key, default_val in ALL_PAGE1_DEFAULTS.items():
        if key in SIDEBAR_SESSION_KEYS and key in st.session_state:
            continue
        if key not in st.session_state and _is_assignable_data_key(key):
            _assign_session_if_allowed(key, _clone_page1_value(st.session_state["_p1_vault"].get(key, default_val)))
    vault = st.session_state["_p1_vault"]
    for key in PAGE1_EXTRA_SYNC_KEYS:
        if key not in st.session_state and key in vault and vault.get(key) not in ("", None):
            if _is_assignable_data_key(key):
                _assign_session_if_allowed(key, vault.get(key))
    for count_key in ("p1_acc_injuries", "p1_acc_deaths", "p1_parties_count"):
        try:
            st.session_state[count_key] = max(0, int(st.session_state.get(count_key) or 0))
        except (TypeError, ValueError):
            st.session_state[count_key] = 0
    if not st.session_state.get("hijri_date") and st.session_state.get("p1_acc_date"):
        st.session_state.hijri_date = st.session_state.p1_acc_date
    def _saved_rows_win(rows):
        if not isinstance(rows, list):
            return False
        for row in rows:
            if not isinstance(row, dict):
                continue
            for key, value in row.items():
                if key == "الطرف":
                    continue
                if str(value or "").strip():
                    return True
        return False

    party_records = vault.get("p1_parties_records")
    if not _saved_rows_win(party_records):
        party_records = _records_from_dynamic_parties(vault) or party_records
    if not isinstance(party_records, list) or not party_records:
        party_records = _blank_parties()
    vehicle_records = vault.get("p1_vehicles_records")
    if not _saved_rows_win(vehicle_records):
        vehicle_records = _records_from_dynamic_vehicles(vault) or vehicle_records
    if not isinstance(vehicle_records, list) or not vehicle_records:
        vehicle_records = _blank_vehicles()
    st.session_state.pop("deleted_vehicle_party_labels", None)
    vault.pop("deleted_vehicle_party_labels", None)
    _fp_cnt = lambda rs: sum(1 for r in (rs or []) if isinstance(r, dict) and (_clean_party_text(r.get("الاسم")) or _first_alias_text(r, _PARTY_ID_ALIASES)))
    _fv_cnt = lambda rs: sum(1 for r in (rs or []) if isinstance(r, dict) and not _is_blank_vehicle_row(r))
    p1_wins = _page1_draft_wins_core_restore()
    if p1_wins:
        _apply_page1_core_fields_from_mapping(vault, st.session_state.get("_p1_loaded_keys"))
        if _saved_rows_win(party_records):
            st.session_state.parties = _clone_page1_value(party_records)
            st.session_state.p1_parties_records = _clone_page1_value(party_records)
        if _saved_rows_win(vehicle_records):
            st.session_state.vehicles = _clone_page1_value(vehicle_records)
            st.session_state.p1_vehicles_records = _clone_page1_value(vehicle_records)
        companion_map = vault.get(COMPANION_VEHICLE_MAP_KEY)
        if isinstance(companion_map, dict):
            _assign_session_if_allowed(COMPANION_VEHICLE_MAP_KEY, dict(companion_map))
    else:
        if "parties" not in st.session_state or _fp_cnt(party_records) > _fp_cnt(st.session_state.get("parties")):
            st.session_state.parties = _clone_page1_value(party_records)
        if "vehicles" not in st.session_state or _fv_cnt(vehicle_records) > _fv_cnt(st.session_state.get("vehicles")):
            st.session_state.vehicles = _clone_page1_value(vehicle_records)
        companion_map = vault.get(COMPANION_VEHICLE_MAP_KEY)
        if isinstance(companion_map, dict) and companion_map and not st.session_state.get(COMPANION_VEHICLE_MAP_KEY):
            _assign_session_if_allowed(COMPANION_VEHICLE_MAP_KEY, dict(companion_map))
    pickle_mtime, p1_mtime, manual_mtime = _page1_restore_mtimes()
    if manual_mtime > pickle_mtime and manual_mtime > p1_mtime:
        try:
            manual_path = Path(get_draft_file_path())
            manual_data = json.loads(manual_path.read_text(encoding="utf-8")) if manual_path.exists() else {}
        except Exception:
            manual_data = {}
        if isinstance(manual_data, dict):
            nested = manual_data.get("page1_data") if isinstance(manual_data.get("page1_data"), dict) else {}
            merged_manual = {**nested, **manual_data}
            _apply_page1_core_fields_from_mapping(merged_manual)
            if isinstance(manual_data.get("parties"), list) and _saved_rows_win(manual_data.get("parties")):
                st.session_state.parties = _clone_page1_value(manual_data.get("parties"))
                st.session_state.p1_parties_records = _clone_page1_value(manual_data.get("parties"))
            if isinstance(manual_data.get("vehicles"), list) and _saved_rows_win(manual_data.get("vehicles")):
                st.session_state.vehicles = _clone_page1_value(manual_data.get("vehicles"))
                st.session_state.p1_vehicles_records = _clone_page1_value(manual_data.get("vehicles"))
            manual_companion = manual_data.get(COMPANION_VEHICLE_MAP_KEY)
            if isinstance(manual_companion, dict):
                _assign_session_if_allowed(COMPANION_VEHICLE_MAP_KEY, dict(manual_companion))
    try:
        _normalize_session_party_vehicle_tables()
    except Exception:
        pass

# مفاتيح بيانات منفصلة عن ودجات text_input — لا تُعيَّن على مفاتيح الودجت مباشرة
SAVED_ACC_NUMBER = "saved_acc_number"
SAVED_ACC_LOCATION = "saved_acc_location"
SAVED_ACC_CAUSE = "saved_acc_cause"
WIDGET_TO_SAVED_ACC = {
    "p1_acc_number": SAVED_ACC_NUMBER,
    "p1_acc_location": SAVED_ACC_LOCATION,
    "p1_acc_cause": SAVED_ACC_CAUSE,
}
PAGE1_CORE_TEXT_KEYS = (
    "p1_acc_number",
    "p1_acc_location",
    "p1_acc_cause",
    "hijri_date",
    "p1_acc_date",
    "p1_acc_time",
)
PAGE1_CORE_SAVED_KEYS = (
    SAVED_ACC_NUMBER,
    SAVED_ACC_LOCATION,
    SAVED_ACC_CAUSE,
    "hijri_date",
    "p1_acc_date",
    "p1_acc_time",
)


def _is_blank_p1_value(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not str(value).strip():
        return True
    if isinstance(value, (list, tuple, dict)) and len(value) == 0:
        return True
    return False


def _read_core_accident_value(widget_key: str):
    """اقرأ من saved_acc_* أولاً ثم الودجت."""
    saved_key = WIDGET_TO_SAVED_ACC.get(widget_key, widget_key)
    saved_val = st.session_state.get(saved_key)
    if not _is_blank_p1_value(saved_val):
        return saved_val
    return st.session_state.get(widget_key, "")


def _snapshot_page1_tables_for_autosave() -> None:
    """انسخ جداول الأطراف/المركبات وخريطة الركاب إلى مفاتيح المسودة قبل الحفظ التلقائي."""
    party_rows = None
    vehicle_rows = None
    try:
        party_rows = _extract_rows_from_editor_state(
            st.session_state.get("p1_parties_editor"),
            st.session_state.get("parties") or st.session_state.get("p1_parties_records") or [],
        )
    except Exception:
        party_rows = None
    if not isinstance(party_rows, list):
        party_rows = st.session_state.get("parties") or st.session_state.get("p1_parties_records")
    try:
        vehicle_rows = _extract_rows_from_editor_state(
            st.session_state.get("p1_vehicles_editor"),
            st.session_state.get("vehicles") or st.session_state.get("p1_vehicles_records") or [],
        )
    except Exception:
        vehicle_rows = None
    if not isinstance(vehicle_rows, list):
        vehicle_rows = st.session_state.get("vehicles") or st.session_state.get("p1_vehicles_records")
    if isinstance(party_rows, list) and party_rows:
        cloned_parties = _normalize_party_identity_rows(_clone_page1_value(party_rows))
        st.session_state["p1_parties_records"] = cloned_parties
        st.session_state["parties"] = _clone_page1_value(cloned_parties)
    if isinstance(vehicle_rows, list) and vehicle_rows:
        cloned_vehicles = _normalize_vehicle_serial_rows(_clone_page1_value(vehicle_rows))
        st.session_state["p1_vehicles_records"] = cloned_vehicles
        st.session_state["vehicles"] = _clone_page1_value(cloned_vehicles)


def sync_page1_to_vault(
    extra_keys: list = None,
    write_disk: bool = False,
    allow_blank_overwrite: bool = False,
):
    """يحدّث الخزنة في الذاكرة. الحفظ التلقائي لا يكتب "" فوق قيم موجودة."""
    if "_p1_vault" not in st.session_state:
        st.session_state["_p1_vault"] = dict(ALL_PAGE1_DEFAULTS)
    vault = st.session_state["_p1_vault"]
    try:
        _snapshot_page1_tables_for_autosave()
    except Exception:
        pass
    # ادفع قيم الودجات إلى saved_acc_* حتى لو فارغة (تفريغ يدوي مقصود)
    for widget_key, saved_key in WIDGET_TO_SAVED_ACC.items():
        if widget_key in st.session_state:
            st.session_state[saved_key] = st.session_state.get(widget_key)
    keys_to_sync = (
        list(ALL_PAGE1_DEFAULTS.keys())
        + list(PAGE1_EXTRA_SYNC_KEYS)
        + ["parties", "vehicles", "p1_parties_records", "p1_vehicles_records", COMPANION_VEHICLE_MAP_KEY]
        + list(extra_keys or [])
    )
    for key in keys_to_sync:
        if key in WIDGET_TO_SAVED_ACC:
            # إن وُجد الودجت في الجلسة فقراءته هي المصدر حتى لو ""
            if key in st.session_state:
                new_val = st.session_state.get(key)
            else:
                new_val = _read_core_accident_value(key)
            old_val = vault.get(key)
            if (
                not allow_blank_overwrite
                and key not in st.session_state
                and _is_blank_p1_value(new_val)
                and not _is_blank_p1_value(old_val)
            ):
                # حماية التنقل بين التبويبات فقط — لا تمنع المسح اليدوي للطرف الأول
                continue
            vault[key] = _clone_page1_value(new_val)
            st.session_state[WIDGET_TO_SAVED_ACC[key]] = _clone_page1_value(new_val)
            continue
        if key not in st.session_state:
            continue
        new_val = st.session_state[key]
        vault[key] = _clone_page1_value(new_val)
    if not write_disk:
        return
    try:
        get_p1_autosave_path(for_write=True).write_text(
            json.dumps(st.session_state["_p1_vault"], ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
    except Exception:
        pass


def ensure_core_accident_fields_from_vault() -> None:
    """أعد رقم/موقع/سبب إلى saved_acc_* فقط؛ ازرع الودجت بـ setdefault دون استبدال."""
    vault = st.session_state.get("_p1_vault")
    if not isinstance(vault, dict):
        vault = {}
    for widget_key, saved_key in WIDGET_TO_SAVED_ACC.items():
        # إن وُجد saved_* (حتى "") فهو تفريغ مقصود — لا تملأه من الخزنة
        if saved_key in st.session_state:
            if widget_key not in st.session_state and not _is_blank_p1_value(st.session_state.get(saved_key)):
                st.session_state[widget_key] = st.session_state.get(saved_key)
            continue
        candidates = (
            vault.get(widget_key),
            vault.get(saved_key),
            st.session_state.get("acc_loc_value") if widget_key == "p1_acc_location" else None,
        )
        best = next((c for c in candidates if not _is_blank_p1_value(c)), None)
        if best is not None:
            st.session_state[saved_key] = _clone_page1_value(best)
        if widget_key not in st.session_state and not _is_blank_p1_value(st.session_state.get(saved_key)):
            st.session_state[widget_key] = st.session_state.get(saved_key)
    for key in ("hijri_date", "p1_acc_date", "p1_acc_time"):
        vault_val = vault.get(key)
        # ازرع فقط عند غياب المفتاح تماماً — لا تستبدل تفريغاً يدوياً
        if key not in st.session_state and not _is_blank_p1_value(vault_val):
            st.session_state[key] = _clone_page1_value(vault_val)
    loc = str(_read_core_accident_value("p1_acc_location") or "").strip()
    if loc:
        st.session_state["acc_loc_value"] = loc
        st.session_state[SAVED_ACC_LOCATION] = loc


def _on_core_accident_field_change() -> None:
    """حفظ فوري عبر saved_acc_* (لا تعيين قسري على مفاتيح text_input)."""
    if "_p1_vault" not in st.session_state:
        st.session_state["_p1_vault"] = dict(ALL_PAGE1_DEFAULTS)
    for widget_key, saved_key in WIDGET_TO_SAVED_ACC.items():
        if widget_key in st.session_state:
            st.session_state[saved_key] = st.session_state.get(widget_key)
            st.session_state["_p1_vault"][widget_key] = _clone_page1_value(st.session_state.get(widget_key))
    loc = str(st.session_state.get(SAVED_ACC_LOCATION) or "").strip()
    if loc:
        st.session_state["acc_loc_value"] = loc
    try:
        get_p1_autosave_path(for_write=True).write_text(
            json.dumps(st.session_state["_p1_vault"], ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
    except Exception:
        pass


def _mirror_page1_fields():
    hijri = str(st.session_state.get("hijri_date") or "")
    if hijri.strip():
        st.session_state["p1_acc_date"] = hijri
    parts = str(st.session_state.get("p1_acc_date") or hijri or "").split("/")
    if len(parts) == 3:
        st.session_state["p1_acc_year"] = parts[0]
        st.session_state["p1_acc_month"] = parts[1]
        st.session_state["p1_acc_day"] = parts[2]
    type_choice = st.session_state.get("p1_acc_type_choice")
    if type_choice:
        st.session_state["p1_acc_type"] = type_choice
    weather_choice = st.session_state.get("p1_acc_weather_choice")
    if weather_choice:
        st.session_state["p1_acc_weather"] = weather_choice
    party_rows = list(st.session_state.get("p1_parties_records") or [])
    vehicle_rows = list(st.session_state.get("p1_vehicles_records") or [])
    st.session_state["p1_parties_count"] = max(len(party_rows), len(vehicle_rows))
    for i in range(1, 11):
        party = party_rows[i - 1] if i <= len(party_rows) else None
        vehicle = vehicle_rows[i - 1] if i <= len(vehicle_rows) else None
        party_map = (
            ("p1_party_name_", "الاسم"),
            ("p1_party_id_", "الهوية / الإقامة"),
            ("p1_party_role_", "المشاركة"),
            ("p1_party_health_", "الحالة"),
            ("p1_party_qual_", "التأهيل"),
        )
        vehicle_map = (
            ("p1_veh_type_", "نوع المركبة"),
            ("p1_veh_plate_", "رقم اللوحة"),
            ("p1_veh_serial_", "الرقم التسلسلي"),
            ("p1_veh_reg_", "نوع الترخيص"),
            ("p1_veh_ins_", "التأمين"),
            ("p1_veh_own_", "ملكية المركبة"),
        )
        for prefix, column in party_map:
            key_name = f"{prefix}{i}"
            if party is None:
                st.session_state[key_name] = ALL_PAGE1_DEFAULTS[key_name]
            else:
                if column == PARTY_ID_COLUMN:
                    st.session_state[key_name] = _first_alias_text(party, _PARTY_ID_ALIASES)
                else:
                    st.session_state[key_name] = str(party.get(column, "") or "")
        for prefix, column in vehicle_map:
            key_name = f"{prefix}{i}"
            if vehicle is None:
                st.session_state[key_name] = ALL_PAGE1_DEFAULTS[key_name]
            else:
                if column == VEHICLE_SERIAL_COLUMN:
                    st.session_state[key_name] = _first_alias_text(vehicle, _VEHICLE_SERIAL_ALIASES)
                else:
                    st.session_state[key_name] = str(vehicle.get(column, "") or "")

def export_page1_payload(extra_keys: list = None) -> dict:
    _mirror_page1_fields()
    sync_page1_to_vault(extra_keys=extra_keys, write_disk=False)
    return dict(st.session_state["_p1_vault"])

def queue_load_page1_payload(saved_dict: dict):
    if not isinstance(saved_dict, dict):
        return
    p1_data = saved_dict.get("page1_data", saved_dict)
    if not isinstance(p1_data, dict):
        p1_data = {}
    filtered = {
        key: p1_data[key]
        for key in ALL_PAGE1_DEFAULTS
        if key in p1_data and _is_assignable_data_key(key)
    }
    for key in PAGE1_EXTRA_SYNC_KEYS:
        if key in p1_data and _is_assignable_data_key(key):
            filtered[key] = p1_data[key]
    # تطابق مفاتيح البيانات: saved_acc_* + p1_acc_* للتوافق
    for widget_key, saved_key in WIDGET_TO_SAVED_ACC.items():
        top_saved = saved_dict.get(saved_key)
        top_widget = saved_dict.get(widget_key)
        best = top_saved if not _is_blank_p1_value(top_saved) else top_widget
        if not _is_blank_p1_value(best):
            if _is_assignable_data_key(widget_key):
                filtered[widget_key] = best
            _assign_session_if_allowed(saved_key, best)
    for key in ("hijri_date", "p1_acc_date", "p1_acc_time"):
        top_val = saved_dict.get(key)
        nested_val = filtered.get(key)
        if not _is_blank_p1_value(top_val) and _is_blank_p1_value(nested_val):
            filtered[key] = top_val
        elif key in saved_dict and key not in filtered and not _is_blank_p1_value(top_val):
            filtered[key] = top_val
    if filtered:
        st.session_state["_p1_pending_load"] = filtered

def reset_page1_payload():
    pending = {}
    for key, value in ALL_PAGE1_DEFAULTS.items():
        pending[key] = _clone_page1_value(value)
    st.session_state["_p1_pending_load"] = pending
    st.session_state.parties = _blank_parties()
    st.session_state.vehicles = _blank_vehicles()
    for key in (
        "p1_parties_editor",
        "p1_vehicles_editor",
        DELETED_VEHICLE_LABELS_KEY,
        "deleted_vehicle_party_labels",
        "_vehicles_eligible_sig",
        "_rendered_vehicle_labels",
        "p1_acc_type_choice",
        "hijri_month_label",
        "hijri_year_label",
        "hijri_date_manual_in",
        "hijri_date_lux_y",
        "hijri_date_lux_m",
        "hijri_date_lux_d",
        "hijri_date_sel_month_ui",
        "hijri_date_sel_year_ui",
    ):
        st.session_state.pop(key, None)
    for day_num in range(1, 31):
        st.session_state.pop(f"hijri_date_d_{day_num}", None)
    p1_path = get_p1_autosave_path(for_write=True)
    if p1_path.exists():
        try:
            p1_path.unlink()
        except Exception:
            pass
    # امسح أيضاً المسودة القديمة المشتركة للعارضة عند التصفير المحلي
    legacy_p1 = _APP_DIR / ".p1_autosave_draft.json"
    if str(st.session_state.get("active_dept_id") or "ardah") == "ardah" and legacy_p1.exists():
        try:
            legacy_p1.unlink()
        except Exception:
            pass

def get_draft_file_path(
    dept_id: str | None = None,
    cid: str | None = None,
    *,
    for_write: bool = False,
) -> str:
    """مسودة معزولة بالقسم + معرف المتصفح؛ العارضة تقرأ المسودة القديمة إن لم توجد مسودة cid."""
    dept = str(dept_id or st.session_state.get("active_dept_id") or "ardah").strip() or "ardah"
    browser = str(cid or get_browser_cid() or "local").strip() or "local"
    safe_cid = re.sub(r"[^A-Za-z0-9_-]", "", browser)[:48] or "local"
    named = _tenant_root(dept) / f"draft_{dept}_{safe_cid}.json"
    if for_write:
        return str(named)
    if dept == "ardah":
        legacy = _APP_DIR / "bayyinah_autosave_draft.json"
        if not named.exists() and legacy.exists():
            return str(legacy)
    return str(named)


DRAFT_FILE_PATH = str(_APP_DIR / "bayyinah_autosave_draft.json")
DEFAULT_REPORT_STATE = {
    "accident_results": "",
    "technical_description": "",
    "legal_opinion": "",
    "liability_ratio_select": "100% الطرف الأول | 0% الطرف الثاني",
    "custom_p1_ratio": 75,
    "p1_title_input": "قائد المركبة الأولى (الطرف الأول)",
    "p2_role_select": "قائد المركبة الثانية (الطرف الثاني)",
    "p2_custom_title": "الطرف الثاني",
    "p1_reasons": "",
    "p2_reasons": "",
    "selected_articles": [],
    "selected_article_parties": {},
    "accident_nature": "حادث مروري اعتيادي (تلفيات مادية)",
    "rights_status": "انقضاء الحق الخاص بالتنازل والصلح، ولا يوجد حق عام",
    "acc_nature_sel": "حادث مروري اعتيادي (تلفيات مادية)",
    "acc_nature_custom": "حادث مروري اعتيادي",
    "rights_sel": "انقضاء الحق الخاص بالتنازل والصلح، ولا يوجد حق عام",
    "rights_custom": "",
    "selected_actions_multi": ["1. صلح وتنازل ميداني نهائي"],
    "actions_taken_editor": "",
    "extra_procedure": "",
    "has_video": "لا فيديو",
    "video_clip_count": 1,
    "video_clips": [],
    "video_source": "كاميرا مراقبة أمنية (CCTV)",
    "video_clarity": "واضح وموثق بختم زمني (تاريخ ووقت)",
    "video_timestamp": "",
    "video_findings": [],
    "video_custom_notes": "",
    "video_injected_text": "",
    "auto_analyze_video": False,
    "results_animal_loss_enabled": False,
    "results_animal_loss_text": "",
    "results_property_damage_enabled": False,
    "results_property_damage_text": "",
    "results_data_fingerprint": None,
    "show_page_numbers": False,
    "include_sketch": True,
    "include_aerial": True,
    "aerial_place": "below",
    "studio_layout_mode": "🖥️ عرض مزدوج: الكروكي التفاعلي وبجانبه خريطة التصوير الجوي",
    "report_media_mode": "كلاهما",
    "saved_satellite_state": {},
    "confirm_clear": False,
    "last_saved_time": "لم يتم الحفظ بعد",
}

# مفاتيح تبويب 3 الثابتة (مواد / قرائن / نسب / نصوص) — لا تُمسَح عند مغادرة التبويب
# حقول نص التبويب3 المقفلة: saved_*_text مصدر الحقيقة + *_is_manual + *_rev لمفتاح الودجت
TAB3_LOCKED_TEXT_SPECS = (
    {
        "id": "accident_results",
        "saved": "saved_accident_results_text",
        "manual": "accident_results_is_manual",
        "rev": "accident_results_rev",
    },
    {
        "id": "technical_description",
        "saved": "saved_technical_description_text",
        "manual": "technical_description_is_manual",
        "rev": "technical_description_rev",
    },
    {
        "id": "p1_reasons",
        "saved": "saved_p1_reasons_text",
        "manual": "p1_reasons_is_manual",
        "rev": "p1_reasons_rev",
        "mirrors": ("legal_opinion",),
    },
    {
        "id": "p2_reasons",
        "saved": "saved_p2_reasons_text",
        "manual": "p2_reasons_is_manual",
        "rev": "p2_reasons_rev",
    },
)
TAB3_LOCKED_TEXT_BY_ID = {spec["id"]: spec for spec in TAB3_LOCKED_TEXT_SPECS}
TAB3_LOCKED_SAVED_KEYS = tuple(spec["saved"] for spec in TAB3_LOCKED_TEXT_SPECS)
TAB3_LOCKED_MANUAL_KEYS = tuple(spec["manual"] for spec in TAB3_LOCKED_TEXT_SPECS)
TAB3_LOCKED_REV_KEYS = tuple(spec["rev"] for spec in TAB3_LOCKED_TEXT_SPECS)

# بنود إضافية لنتائج الحادث — مصدر الحقيقة saved_*؛ الودجات UI فقط
RESULTS_ANIMAL_DEFAULT = "نفوق حيوانات/مواشي أو حيوان أليف"
RESULTS_PROP_DEFAULT = "تلفيات ممتلكات عامة أو خاصة"
SAVED_HAS_ANIMALS = "saved_has_animals"
SAVED_ANIMALS_DESC = "saved_animals_desc"
SAVED_HAS_PROP = "saved_has_prop"
SAVED_PROP_DESC = "saved_prop_desc"
RESULTS_EXTRA_SAVED_KEYS = (
    SAVED_HAS_ANIMALS,
    SAVED_ANIMALS_DESC,
    SAVED_HAS_PROP,
    SAVED_PROP_DESC,
)
RESULTS_EXTRA_WIDGET_KEYS = (
    "results_animal_loss_enabled",
    "results_animal_loss_text",
    "results_property_damage_enabled",
    "results_property_damage_text",
)
_LAST_ANIMAL_RESULT_BODY = "_last_animal_result_body"
_LAST_PROP_RESULT_BODY = "_last_prop_result_body"

SAVED_LIABILITY_RATIO_SELECT = "saved_liability_ratio_select"
LIABILITY_RATIO_IS_MANUAL = "liability_ratio_is_manual"
LIABILITY_RATIO_RESTORE_FLAG = "_restore_liability_ratio_auto"

SPEED_SCOPE_NONE = "لا يوجد تجاوز سرعة مسجل"
SPEED_SCOPE_P1 = "الطرف الأول"
SPEED_SCOPE_P2 = "الطرف الثاني"
SPEED_SCOPE_BOTH = "كلاهما"
SPEED_SCOPE_OPTIONS = (SPEED_SCOPE_NONE, SPEED_SCOPE_P1, SPEED_SCOPE_P2, SPEED_SCOPE_BOTH)
SPEED_PROOF_STATEMENT = "حسب إفادته وإقراره"
SPEED_PROOF_INSPECTION = "حسب الرصد والمعاينة الفنية"
SPEED_PROOF_OPTIONS = (SPEED_PROOF_STATEMENT, SPEED_PROOF_INSPECTION)
TAADDI_ABSENT = "✅ انتفاء التعدي والتفريط (إثبات خلو القضية في خاتمة الرأي والمسؤولية)"
TAADDI_ESTABLISHED = "⚠️ ثبوت حالة تعدٍّ أو تفريط بموجب المادة (62) واللائحة (62/1)"
TAADDI_HIDDEN = "➖ عدم إظهار الخاتمة (للحوادث البسيطة العادية)"
TAADDI_MODE_OPTIONS = (TAADDI_ABSENT, TAADDI_ESTABLISHED, TAADDI_HIDDEN)
PERSISTED_SPEED_SCOPE = "_persisted_speed_party_scope"
PERSISTED_SPEED_P1_LIMIT = "_persisted_speed_p1_limit"
PERSISTED_SPEED_P1_ACTUAL = "_persisted_speed_p1_actual"
PERSISTED_SPEED_P1_PROOF = "_persisted_speed_p1_proof"
PERSISTED_SPEED_P2_LIMIT = "_persisted_speed_p2_limit"
PERSISTED_SPEED_P2_ACTUAL = "_persisted_speed_p2_actual"
PERSISTED_SPEED_P2_PROOF = "_persisted_speed_p2_proof"
PERSISTED_TAADDI_MODE = "_persisted_taaddi_mode"
PERSISTED_TAADDI_MODE_MANUAL = "_persisted_taaddi_mode_manual"
PERSISTED_TAADDI_TEXT = "_persisted_taaddi_conclusion"
PERSISTED_TAADDI_TEXT_MANUAL = "_persisted_taaddi_text_manual"
_SPEED_BANDS_8_1 = (
    (10, 20, 1, "تجاوز السرعة المحددة للطريق بأكثر من (10) كلم/ساعة إلى (20) كلم/ساعة"),
    (20, 30, 2, "تجاوز السرعة المحددة للطريق بأكثر من (20) كلم/ساعة إلى (30) كلم/ساعة"),
    (30, 40, 3, "تجاوز السرعة المحددة للطريق بأكثر من (30) كلم/ساعة إلى (40) كلم/ساعة"),
    (40, 50, 4, "تجاوز السرعة المحددة للطريق بأكثر من (40) كلم/ساعة إلى (50) كلم/ساعة"),
    (50, None, 5, "تجاوز السرعة المحددة للطريق بأكثر من (50) كلم/ساعة"),
)
_SPEED_BANDS_8_2 = (
    (5, 10, 1, "تجاوز السرعة المحددة للطريق بأكثر من (5) كلم/ساعة إلى (10) كلم/ساعة"),
    (10, 20, 2, "تجاوز السرعة المحددة للطريق بأكثر من (10) كلم/ساعة إلى (20) كلم/ساعة"),
    (20, 30, 3, "تجاوز السرعة المحددة للطريق بأكثر من (20) كلم/ساعة إلى (30) كلم/ساعة"),
    (30, None, 4, "تجاوز السرعة المحددة للطريق بأكثر من (30) كلم/ساعة"),
)

TAB3_PERMANENT_KEYS = (
    "selected_articles",
    "selected_article_parties",
    "accident_results",
    "technical_description",
    "legal_opinion",
    "liability_ratio_select",
    SAVED_LIABILITY_RATIO_SELECT,
    LIABILITY_RATIO_IS_MANUAL,
    "custom_p1_ratio",
    "p1_ratio",
    "p2_ratio",
    "p1_title_input",
    "p2_role_select",
    "p2_custom_title",
    "p2_title",
    "p1_reasons",
    "p2_reasons",
    *TAB3_LOCKED_SAVED_KEYS,
    *TAB3_LOCKED_MANUAL_KEYS,
    *TAB3_LOCKED_REV_KEYS,
    "liability_html",
    SAVED_OPINION_TEXT,
    "acc_nature_sel",
    "acc_nature_custom",
    "accident_nature",
    "rights_sel",
    "rights_custom",
    "rights_status",
    "selected_actions_multi",
    "actions_taken_editor",
    "final_actions_html",
    *PROCEDURES_PERSIST_KEYS,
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
    "results_animal_loss_enabled",
    "results_animal_loss_text",
    "results_property_damage_enabled",
    "results_property_damage_text",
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
    "_persisted_accident_classification",
    "_persisted_rights_status",
    "_persisted_selected_actions",
    "_persisted_actions_final_text",
    "_persisted_actions_locked",
    "_persisted_accident_results",
    "_persisted_technical_description",
    "_persisted_liability_ratio",
    "_persisted_selected_articles",
    "_persisted_p1_reasons",
    "_persisted_p2_reasons",
    "_persisted_speed_party_scope",
    "_persisted_speed_p1_limit",
    "_persisted_speed_p1_actual",
    "_persisted_speed_p1_proof",
    "_persisted_speed_p2_limit",
    "_persisted_speed_p2_actual",
    "_persisted_speed_p2_proof",
    "_persisted_taaddi_mode",
    "_persisted_taaddi_mode_manual",
    "_persisted_taaddi_conclusion",
    "_persisted_taaddi_text_manual",
    "_persisted_video_doc",
    "_persisted_gallery_photos",
    "_persisted_sketch_state",
    PERSISTED_VEHICLE_OWNERSHIP,
)
def get_permanent_form_disk(dept_id: str | None = None) -> Path:
    dept = str(dept_id or st.session_state.get("active_dept_id") or "ardah").strip() or "ardah"
    if dept == "ardah":
        return _APP_DIR / ".bayyinah_persistence" / "permanent_form.json"
    return _tenant_root(dept) / ".bayyinah_persistence" / "permanent_form.json"


_PERMANENT_FORM_DISK = get_permanent_form_disk("ardah")


def _is_blank_form_value(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    if isinstance(value, (list, tuple, dict)) and len(value) == 0:
        return True
    return False


def _clone_form_value(value):
    if isinstance(value, list):
        return [dict(item) if isinstance(item, dict) else item for item in value]
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, tuple):
        return tuple(value)
    return value


_TAB3_TEXT_GUARD = {
    "accident_results": ("_results_manual_locked", "_results_manual_cleared", "_persisted_results_text"),
    "technical_description": ("_how_manual_locked", "_how_manual_cleared", "_persisted_technical_description"),
    "p1_reasons": ("_p1_reasons_manual_locked", "_p1_reasons_manual_cleared", "_persisted_p1_reasons"),
    "p2_reasons": ("_p2_reasons_manual_locked", "_p2_reasons_manual_cleared", "_persisted_p2_reasons"),
}


def _tab3_guard_keys(field_id: str) -> tuple[str, str, str]:
    return _TAB3_TEXT_GUARD.get(field_id, ("", "", ""))


def _tab3_text_is_locked(field_id: str) -> bool:
    lock_key, _cleared_key, _text_key = _tab3_guard_keys(field_id)
    return bool(lock_key and st.session_state.get(lock_key))


def _tab3_text_is_cleared(field_id: str) -> bool:
    _lock_key, cleared_key, _text_key = _tab3_guard_keys(field_id)
    return bool(cleared_key and st.session_state.get(cleared_key))


def _ensure_tab3_locked_text_defaults() -> None:
    for spec in TAB3_LOCKED_TEXT_SPECS:
        st.session_state.setdefault(spec["manual"], False)
        st.session_state.setdefault(spec["rev"], 0)
        lock_key, cleared_key, _text_key = _tab3_guard_keys(spec["id"])
        if lock_key:
            st.session_state.setdefault(lock_key, False)
            st.session_state.setdefault(cleared_key, False)
        # التهيئة الأولية لا تُنشئ "" — الفراغ الصريح يبقى فقط بعد زر المسح
        if spec["saved"] not in st.session_state:
            if st.session_state.get(cleared_key):
                st.session_state[spec["saved"]] = ""
                continue
            legacy = st.session_state.get(spec["id"])
            if not _is_blank_form_value(legacy) and not st.session_state.get(lock_key):
                st.session_state[spec["saved"]] = str(legacy)


def _tab3_text_widget_key(field_id: str) -> str:
    rev = int(st.session_state.get(f"{field_id}_rev") or 0)
    return f"{field_id}_ta_{rev}"


def _read_tab3_saved_text(field_id: str) -> str:
    spec = TAB3_LOCKED_TEXT_BY_ID.get(field_id)
    if not spec:
        return str(st.session_state.get(field_id) or "")
    saved = st.session_state.get(spec["saved"])
    if saved is not None and str(saved) != "":
        return str(saved)
    if spec["saved"] in st.session_state:
        return str(saved or "")
    return str(st.session_state.get(field_id) or "")


def _write_tab3_saved_text(field_id: str, text: str, *, mark_manual: bool | None = None) -> None:
    spec = TAB3_LOCKED_TEXT_BY_ID.get(field_id)
    cleaned = str(text or "")
    if field_id in ("p1_reasons", "p2_reasons", "technical_description"):
        cleaned = cleaned.replace(
            "من اللائحة التنفيذية من نظام المرور ولائحته التنفيذية",
            "من اللائحة التنفيذية لنظام المرور",
        ).replace(
            "من اللائحة التنفيذية من نظام المرور",
            "من اللائحة التنفيذية لنظام المرور",
        )
    if not spec:
        st.session_state[field_id] = cleaned
        return
    st.session_state[spec["saved"]] = cleaned
    # مرآة للتوافق مع الكود القديم/الظل — ليست مفتاح ودجت
    st.session_state[field_id] = st.session_state[spec["saved"]]
    for mirror in spec.get("mirrors") or ():
        st.session_state[mirror] = st.session_state[spec["saved"]]
    if mark_manual is True:
        st.session_state[spec["manual"]] = True
    elif mark_manual is False:
        st.session_state[spec["manual"]] = False
    _lock_key, _cleared_key, shadow_key = _tab3_guard_keys(field_id)
    held = bool(st.session_state.get(_lock_key) or st.session_state.get(_cleared_key))
    if shadow_key:
        if _is_blank_form_value(cleaned) and not held:
            st.session_state.pop(shadow_key, None)
        else:
            st.session_state[shadow_key] = cleaned
    if field_id == "accident_results" and not held and _is_blank_form_value(cleaned):
        st.session_state.pop("_persisted_accident_results", None)


def _tab3_text_is_manual(field_id: str) -> bool:
    """قفل التوليد: تعديل لوحة المفاتيح أو مسح صريح فقط. التهيئة الفارغة ليست قفلاً."""
    if _tab3_text_is_locked(field_id) or _tab3_text_is_cleared(field_id):
        return True
    if field_id == "accident_results":
        return False
    spec = TAB3_LOCKED_TEXT_BY_ID.get(field_id)
    if not spec or not st.session_state.get(spec["manual"]):
        return False
    return not _is_blank_form_value(_read_tab3_saved_text(field_id))


def _make_tab3_text_on_change(field_id: str, widget_key: str):
    def _on_change() -> None:
        text = str(st.session_state.get(widget_key, "") or "")
        lock_key, cleared_key, text_key = _tab3_guard_keys(field_id)
        if lock_key:
            st.session_state[lock_key] = True
            st.session_state[cleared_key] = False
            st.session_state[text_key] = text
        _write_tab3_saved_text(field_id, text, mark_manual=True)
        try:
            sync_permanent_form_data(reason=f"tab3_text_{field_id}")
        except Exception:
            pass

    return _on_change


def _bump_tab3_text_rev(field_id: str) -> None:
    spec = TAB3_LOCKED_TEXT_BY_ID.get(field_id)
    if not spec:
        return
    try:
        st.session_state[spec["rev"]] = int(st.session_state.get(spec["rev"]) or 0) + 1
    except (TypeError, ValueError):
        st.session_state[spec["rev"]] = 1


def clear_tab3_locked_text(field_id: str) -> None:
    """فرّغ نص حقل التبويب3 بطلب صريح من زر المسح، ولا يُعاد توليده تلقائياً."""
    spec = TAB3_LOCKED_TEXT_BY_ID.get(field_id)
    if not spec:
        st.session_state[field_id] = ""
        return
    lock_key, cleared_key, text_key = _tab3_guard_keys(field_id)
    if cleared_key:
        st.session_state[cleared_key] = True
        st.session_state[lock_key] = False
        st.session_state[text_key] = ""
    _write_tab3_saved_text(field_id, "", mark_manual=True)
    _bump_tab3_text_rev(field_id)
    # أفرغ الظل الدائم حتى لا يعيد reinject النص القديم
    shadow = st.session_state.get("_PERMANENT_FORM_DATA_")
    if isinstance(shadow, dict):
        shadow[spec["saved"]] = ""
        shadow[field_id] = ""
        shadow[spec["manual"]] = True
        for mirror in spec.get("mirrors") or ():
            shadow[mirror] = ""
        st.session_state["_PERMANENT_FORM_DATA_"] = shadow
    try:
        sync_permanent_form_data(reason=f"clear_{field_id}")
    except Exception:
        pass


def render_tab3_locked_text_area(field_id: str, label: str, height: int = 110):
    """text_area مثبت: on_change يحفظ ويقفل؛ أزرار استعادة/مسح مستقلة لكل طرف."""
    _ensure_tab3_locked_text_defaults()
    spec = TAB3_LOCKED_TEXT_BY_ID[field_id]
    rev = int(st.session_state.get(spec["rev"]) or 0)
    widget_key = _tab3_text_widget_key(field_id)
    saved_now = _read_tab3_saved_text(field_id)
    if widget_key not in st.session_state:
        st.session_state[widget_key] = saved_now
    elif not _tab3_text_is_manual(field_id) and str(st.session_state.get(widget_key) or "") != saved_now:
        st.session_state[widget_key] = saved_now
    if field_id == "technical_description":
        head_l, head_m, head_r = st.columns([3.0, 2.0, 1.6])
    else:
        head_l, head_r = st.columns([3.4, 1.8])
        head_m = None
    with head_r:
        if _tab3_text_is_manual(field_id):
            st.caption("🔒 تعديل يدوي")
        btn_a, btn_b = st.columns(2)
        with btn_a:
            if st.button(
                "استعادة تلقائية",
                key=f"restore_auto_{field_id}_{rev}",
                use_container_width=True,
            ):
                lock_key, cleared_key, text_key = _tab3_guard_keys(field_id)
                st.session_state[spec["manual"]] = False
                if lock_key:
                    st.session_state[lock_key] = False
                    st.session_state[cleared_key] = False
                    st.session_state.pop(text_key, None)
                if field_id == "accident_results":
                    restored = _strip_results_lead_in(build_accident_results_text())
                    _write_tab3_saved_text(field_id, restored, mark_manual=False)
                    st.session_state.pop("results_data_fingerprint", None)
                    _bump_tab3_text_rev(field_id)
                elif field_id == "technical_description":
                    st.session_state.pop("tab3_content_fingerprint", None)
                    try:
                        apply_full_accident_narrative(force=True)
                    except Exception:
                        st.session_state["_pending_full_narrative_force"] = True
                else:
                    st.session_state.pop("tab3_content_fingerprint", None)
                    _bump_tab3_text_rev(field_id)
                st.rerun()
        with btn_b:
            if st.button(
                "🗑️ مسح النص",
                key=f"clear_text_{field_id}_{rev}",
                use_container_width=True,
            ):
                clear_tab3_locked_text(field_id)
                st.rerun()
    if head_m is not None:
        with head_m:
            if st.button(
                "🔄 توليد الصياغة الفنية الكاملة للحادث تلقائياً",
                key=f"regen_full_narrative_{rev}",
                use_container_width=True,
            ):
                try:
                    apply_full_accident_narrative(force=True)
                except Exception:
                    st.session_state["_pending_full_narrative_force"] = True
                st.rerun()
    with head_l:
        st.text_area(
            label,
            key=widget_key,
            height=height,
            on_change=_make_tab3_text_on_change(field_id, widget_key),
        )
    # حافظ على المرآة بعد الرسم. التهيئة الفارغة لا تُقفل، والمسح الصريح يبقى فارغاً.
    widget_val = st.session_state.get(widget_key, _read_tab3_saved_text(field_id))
    if (
        not _tab3_text_is_manual(field_id)
        and _is_blank_form_value(widget_val)
        and not _is_blank_form_value(_read_tab3_saved_text(field_id))
    ):
        widget_val = _read_tab3_saved_text(field_id)
    _write_tab3_saved_text(
        field_id,
        widget_val,
        mark_manual=True if _tab3_text_is_locked(field_id) or _tab3_text_is_cleared(field_id) else None,
    )
    return _read_tab3_saved_text(field_id)



def _clear_zero_ratio_liability_reasons(p1_ratio: int, p2_ratio: int) -> None:
    """إذا أصبحت نسبة أي طرف 0% امسح أسباب إدانته من الحقل والظل والتقرير."""
    changed = False
    for field_id, ratio in (("p1_reasons", p1_ratio), ("p2_reasons", p2_ratio)):
        if int(ratio or 0) > 0:
            continue
        current = str(_read_tab3_saved_text(field_id) or "")
        if current.strip():
            clear_tab3_locked_text(field_id)
            changed = True
        else:
            # نسبة 0% مسح مقصود، وليس تهيئة فارغة
            _lock_key, _cleared_key, _text_key = _tab3_guard_keys(field_id)
            if _cleared_key:
                st.session_state[_cleared_key] = True
                st.session_state[_lock_key] = False
                st.session_state[_text_key] = ""
            _write_tab3_saved_text(field_id, "", mark_manual=True)
            shadow = st.session_state.get("_PERMANENT_FORM_DATA_")
            spec = TAB3_LOCKED_TEXT_BY_ID.get(field_id)
            if isinstance(shadow, dict) and spec:
                if shadow.get(spec["saved"]) not in ("", None) or shadow.get(field_id) not in ("", None):
                    shadow[spec["saved"]] = ""
                    shadow[field_id] = ""
                    shadow[spec["manual"]] = True
                    st.session_state["_PERMANENT_FORM_DATA_"] = shadow
                    changed = True
    if changed:
        st.session_state.pop("liability_html", None)
        st.session_state.pop(SAVED_OPINION_TEXT, None)


def _sync_expired_license_reasons(p1_ratio=None, p2_ratio=None) -> None:
    """أدرج سطر الرخصة المنتهية في أسباب الطرف إن كانت نسبته أكبر من صفر، واحذفه عند العودة إلى مؤهل."""
    if p1_ratio is None:
        try:
            p1_ratio = int(st.session_state.get("p1_ratio") or 0)
        except (TypeError, ValueError):
            p1_ratio = 0
    if p2_ratio is None:
        try:
            p2_ratio = int(st.session_state.get("p2_ratio") or 0)
        except (TypeError, ValueError):
            p2_ratio = 0
    try:
        drivers = _party_rows_for_liability(st.session_state.get("parties") or [])
    except Exception:
        drivers = []
    for idx, ratio, field in ((1, int(p1_ratio or 0), "p1_reasons"), (2, int(p2_ratio or 0), "p2_reasons")):
        party = drivers[idx - 1] if idx - 1 < len(drivers) else None
        try:
            current = _read_tab3_saved_text(field)
        except Exception:
            current = str(st.session_state.get(field) or "")
        kept = [
            ln for ln in str(current or "").splitlines()
            if not _reason_line_is_expired_license(ln)
        ]
        expired = bool(party) and _is_expired_license_driver(party)
        if expired and ratio > 0:
            kept.append(EXPIRED_LICENSE_OFFICIAL_LINE)
        new_text = "\n".join(ln for ln in kept if str(ln).strip()).strip()
        widget_key = ""
        try:
            widget_key = _tab3_text_widget_key(field)
        except Exception:
            widget_key = ""
        widget_now = str(st.session_state.get(widget_key) or "") if widget_key else ""
        if new_text == str(current or "").strip() and (not widget_key or widget_now.strip() == new_text):
            continue
        try:
            _write_tab3_saved_text(field, new_text, mark_manual=None)
        except Exception:
            st.session_state[field] = new_text
        if widget_key:
            try:
                st.session_state[widget_key] = new_text
            except Exception:
                pass
        st.session_state.pop("liability_html", None)
        try:
            st.session_state.pop(SAVED_OPINION_TEXT, None)
        except Exception:
            pass


def _sync_insurance_8c_reasons(p1_ratio=None, p2_ratio=None) -> None:
    """أدرج 8/ج بصفته مالكاً فقط عند السائق المالك، واحذفها من مخالفات السائق غير المالك."""
    if p1_ratio is None:
        try:
            p1_ratio = int(st.session_state.get("p1_ratio") or 0)
        except (TypeError, ValueError):
            p1_ratio = 0
    if p2_ratio is None:
        try:
            p2_ratio = int(st.session_state.get("p2_ratio") or 0)
        except (TypeError, ValueError):
            p2_ratio = 0
    for idx, ratio, field in ((1, int(p1_ratio or 0), "p1_reasons"), (2, int(p2_ratio or 0), "p2_reasons")):
        veh = _vehicle_for_liability_slot(idx)
        try:
            current = _read_tab3_saved_text(field)
        except Exception:
            current = str(st.session_state.get(field) or "")
        kept = [
            ln for ln in str(current or "").splitlines()
            if not _reason_line_is_insurance_8c(ln)
        ]
        if _vehicle_is_uninsured(veh) and _vehicle_driver_is_owner(veh) and ratio > 0:
            kept.append(INSURANCE_OWNER_DRIVER_LINE)
        new_text = "\n".join(ln for ln in kept if str(ln).strip()).strip()
        widget_key = ""
        try:
            widget_key = _tab3_text_widget_key(field)
        except Exception:
            widget_key = ""
        widget_now = str(st.session_state.get(widget_key) or "") if widget_key else ""
        if new_text == str(current or "").strip() and (not widget_key or widget_now.strip() == new_text):
            continue
        try:
            _write_tab3_saved_text(field, new_text, mark_manual=None)
        except Exception:
            st.session_state[field] = new_text
        if widget_key:
            try:
                st.session_state[widget_key] = new_text
            except Exception:
                pass
        st.session_state.pop("liability_html", None)
        try:
            st.session_state.pop(SAVED_OPINION_TEXT, None)
        except Exception:
            pass


def _speed_int(value) -> int:
    try:
        if value is None or value == "":
            return 0
        return int(value)
    except (TypeError, ValueError):
        return 0


def _match_speed_band(limit, actual) -> dict | None:
    """شريحة جدول (8/1) للطرق 120 فأقل، وجدول (8/2) لطريق 140. الفرق = الفعلية − النظامية."""
    road = _speed_int(limit)
    driven = _speed_int(actual)
    if road <= 0 or driven <= 0:
        return None
    excess = driven - road
    if excess <= 0:
        return None
    table = "8/2" if road >= 140 else "8/1"
    bands = _SPEED_BANDS_8_2 if table == "8/2" else _SPEED_BANDS_8_1
    ceiling = 30 if table == "8/2" else 50
    found = None
    for low, high, para, body in bands:
        if excess > low and (high is None or excess <= high):
            found = (para, body)
            break
    return {
        "table": table,
        "para": None if found is None else found[0],
        "body": "" if found is None else found[1],
        "excess": excess,
        "limit": road,
        "actual": driven,
        "ceiling": ceiling,
        "over_ceiling": bool(found and excess > ceiling),
    }


def _speed_scope_slots() -> list[int]:
    scope = str(st.session_state.get(PERSISTED_SPEED_SCOPE) or SPEED_SCOPE_NONE)
    slots = []
    if scope in (SPEED_SCOPE_P1, SPEED_SCOPE_BOTH):
        slots.append(1)
    if scope in (SPEED_SCOPE_P2, SPEED_SCOPE_BOTH):
        slots.append(2)
    if _is_single_independent_liability_case():
        slots = [idx for idx in slots if idx != 2]
    return slots


def _speed_slot_values(idx: int) -> tuple[int, int, str]:
    if int(idx) == 1:
        limit = st.session_state.get(PERSISTED_SPEED_P1_LIMIT)
        actual = st.session_state.get(PERSISTED_SPEED_P1_ACTUAL)
        proof = st.session_state.get(PERSISTED_SPEED_P1_PROOF) or SPEED_PROOF_STATEMENT
    else:
        limit = st.session_state.get(PERSISTED_SPEED_P2_LIMIT)
        actual = st.session_state.get(PERSISTED_SPEED_P2_ACTUAL)
        proof = st.session_state.get(PERSISTED_SPEED_P2_PROOF) or SPEED_PROOF_STATEMENT
    if proof not in SPEED_PROOF_OPTIONS:
        proof = SPEED_PROOF_STATEMENT
    return _speed_int(limit), _speed_int(actual), proof


def _speed_proof_phrase(proof: str) -> str:
    if proof == SPEED_PROOF_INSPECTION:
        return "حسب الرصد والمعاينة الفنية"
    return "حسب إفادته"


def _speed_actor(idx: int) -> str:
    return "قائد المركبة الأولى" if int(idx) == 1 else "قائد المركبة الثانية"


def _speed_violation_line_for_slot(idx: int) -> str:
    if int(idx) not in _speed_scope_slots():
        return ""
    limit, actual, proof = _speed_slot_values(idx)
    band = _match_speed_band(limit, actual)
    if not band or not band.get("para"):
        return ""
    return (
        f"المادة (68) الفقرة (8) من نظام المرور والفقرة ({band['para']}) من جدول المخالفات رقم ({band['table']}) الملحق بالنظام، "
        f"والتي تنص على: ( {band['body']} )؛ وذلك {_speed_proof_phrase(proof)} بقيادة مركبته بسرعة ({band['actual']}) كلم/ساعة "
        f"على طريق محددة سرعته النظامية بـ ({band['limit']}) كلم/ساعة."
    )


def _speed_records() -> list[dict]:
    rows = []
    for idx in _speed_scope_slots():
        limit, actual, proof = _speed_slot_values(idx)
        band = _match_speed_band(limit, actual)
        if not band:
            continue
        band = dict(band)
        band["idx"] = idx
        band["proof"] = proof
        rows.append(band)
    return rows


def _taaddi_conduct_triggers() -> list[str]:
    ids = {str(item) for item in (st.session_state.get("selected_articles") or [])}
    labels = []
    art_map = globals().get("TRAFFIC_LAW_BY_ID") or {}
    if isinstance(art_map, dict):
        for aid in ids:
            art = art_map.get(aid)
            if isinstance(art, dict):
                labels.append(str(art.get("label") or ""))
    blob = " ".join((
        str(st.session_state.get("p1_acc_cause") or ""),
        str(st.session_state.get(SAVED_ACC_CAUSE) or ""),
        " ".join(labels),
    ))
    found = []
    if "art_50_red_light" in ids or "ضوء أحمر" in blob or "إشارة حمراء" in blob:
        found.append("تجاوز إشارة المرور الضوئية أثناء الضوء الأحمر")
    if "art_53_wrong_way" in ids or "عكس السير" in blob or "الاتجاه المعاكس لحركة السير" in blob:
        found.append("قيادة المركبة بالاتجاه المعاكس لحركة السير")
    if "art_69_drifting" in ids or "تفحيط" in blob:
        found.append("ممارسة التفحيط أو الاستعراض بالمركبة")
    if any(token in blob for token in ("مسكر", "مخدر", "تحت تأثير")):
        found.append("قيادة المركبة تحت تأثير مسكر أو مخدر")
    return found


def _accident_is_casualty() -> bool:
    try:
        deaths = int(st.session_state.get("p1_acc_deaths") or 0)
    except (TypeError, ValueError):
        deaths = 0
    try:
        injuries = int(st.session_state.get("p1_acc_injuries") or 0)
    except (TypeError, ValueError):
        injuries = 0
    if deaths > 0 or injuries > 0:
        return True
    nature = str(
        st.session_state.get(PERSISTED_ACCIDENT_CLASSIFICATION)
        or st.session_state.get("accident_nature")
        or st.session_state.get("acc_nature_sel")
        or ""
    )
    return any(token in nature for token in ("وفاة", "إصاب", "دهس", "جسيم"))


def _speed_over_ceiling() -> bool:
    return any(bool(row.get("over_ceiling")) for row in _speed_records())


def _suggest_taaddi_mode() -> str:
    if _speed_over_ceiling() or _taaddi_conduct_triggers():
        return TAADDI_ESTABLISHED
    if _accident_is_casualty():
        return TAADDI_ABSENT
    return TAADDI_HIDDEN


def _road_ceiling_phrase(table: str) -> tuple[str, int]:
    if table == "8/2":
        return "الطرق المحددة سرعتها بـ (140 كلم/ساعة)", 30
    return "الطرق المحددة سرعتها بـ (120 كلم/ساعة فأقل)", 50


def _build_taaddi_conclusion(mode: str | None = None) -> str:
    mode = str(mode if mode is not None else st.session_state.get(PERSISTED_TAADDI_MODE) or "")
    if mode == TAADDI_HIDDEN:
        return ""
    records = [row for row in _speed_records() if row.get("para")]
    if mode == TAADDI_ESTABLISHED:
        bits = []
        for row in records:
            if not row.get("over_ceiling"):
                continue
            road, ceiling = _road_ceiling_phrase(row["table"])
            bits.append(
                f"تجاوز السرعة من {_speed_actor(row['idx'])} بواقع ({row['excess']}) كلم/ساعة فوق سرعة الطريق المحددة بـ ({row['limit']}) كلم/ساعة، "
                f"وهو ما زاد على ({ceiling}) كلم/ساعة في {road}"
            )
        bits.extend(_taaddi_conduct_triggers())
        reason = "، و".join(bits) or "ثبوت إحدى حالات التعدي أو التفريط المنصوص عليها نظاماً"
        return (
            "التكييف النظامي للتعدي والتفريط (المادة 62): وبفحص وقائع الحادث استناداً إلى المادة (62) من نظام المرور والفقرة (62/1) من لائحته التنفيذية، "
            f"تبيّن ثبوت حالة تعدٍّ أو تفريط موجبة للوصف الجنائي المشدد في هذه القضية؛ وذلك لـ{reason}."
        )
    under = [row for row in records if not row.get("over_ceiling")]
    if under and len(under) == len(records):
        clauses = []
        for row in under:
            road, ceiling = _road_ceiling_phrase(row["table"])
            admitted = (
                "الثابت بالرصد والمعاينة الفنية على"
                if row.get("proof") == SPEED_PROOF_INSPECTION
                else "المقرّ به من"
            )
            clauses.append(
                f"مقدار تجاوز السرعة {admitted} {_speed_actor(row['idx'])} "
                f"(بواقع {row['excess']} كلم/ساعة فوق سرعة الطريق المحددة بـ {row['limit']} كلم/ساعة) "
                f"لم يتجاوز الحد النظامي الموجب للتعدي والتفريط في {road} وهو ما زاد على ({ceiling}) كلم/ساعة"
            )
        joined = "، و".join(clauses)
        return (
            "التكييف النظامي للتعدي والتفريط (المادة 62): وبفحص وقائع الحادث استناداً إلى المادة (62) من نظام المرور والفقرة (62/1) من لائحته التنفيذية، "
            "تبيّن انتفاء حالات التعدي أو التفريط الموجبة للوصف الجنائي المشدد في هذه القضية؛ إذ إن "
            f"{joined}، كما خلت الواقعة من سائر صور التعدي والتفريط المنصوص عليها نظاماً."
        )
    return (
        "التكييف النظامي للتعدي والتفريط (المادة 62): وبفحص وقائع الحادث ومعاينته الفنية استناداً إلى المادة (62) من نظام المرور والفقرة (62/1) من لائحته التنفيذية، "
        "تبيّن انتفاء حالات التعدي أو التفريط المنصوص عليها نظاماً في هذه القضية، وانحصار المسؤولية في نطاق الخطأ المروري وفق النسب الموضحة أعلاه."
    )


def _refresh_taaddi_autotext() -> None:
    if st.session_state.get(PERSISTED_TAADDI_TEXT_MANUAL):
        return
    mode = str(st.session_state.get(PERSISTED_TAADDI_MODE) or "")
    if mode == TAADDI_HIDDEN:
        return
    st.session_state[PERSISTED_TAADDI_TEXT] = _build_taaddi_conclusion(mode)


def _sync_speed_violation_reasons(p1_ratio=None, p2_ratio=None) -> None:
    """أدرج بند تجاوز السرعة في أسباب الطرف صاحب النسبة الأكبر من صفر، واحذفه عند إلغاء الرصد."""
    if p1_ratio is None:
        try:
            p1_ratio = int(st.session_state.get("p1_ratio") or 0)
        except (TypeError, ValueError):
            p1_ratio = 0
    if p2_ratio is None:
        try:
            p2_ratio = int(st.session_state.get("p2_ratio") or 0)
        except (TypeError, ValueError):
            p2_ratio = 0
    for idx, ratio, field in ((1, int(p1_ratio or 0), "p1_reasons"), (2, int(p2_ratio or 0), "p2_reasons")):
        try:
            current = _read_tab3_saved_text(field)
        except Exception:
            current = str(st.session_state.get(field) or "")
        kept = [ln for ln in str(current or "").splitlines() if not _reason_line_is_speed_excess(ln)]
        if ratio > 0:
            line = _speed_violation_line_for_slot(idx)
            if line:
                kept.append(line)
        new_text = "\n".join(ln for ln in kept if str(ln).strip()).strip()
        widget_key = ""
        try:
            widget_key = _tab3_text_widget_key(field)
        except Exception:
            widget_key = ""
        widget_now = str(st.session_state.get(widget_key) or "") if widget_key else ""
        if new_text == str(current or "").strip() and (not widget_key or widget_now.strip() == new_text):
            continue
        try:
            _write_tab3_saved_text(field, new_text, mark_manual=None)
        except Exception:
            st.session_state[field] = new_text
        if widget_key:
            try:
                st.session_state[widget_key] = new_text
            except Exception:
                pass
        st.session_state.pop("liability_html", None)
        try:
            st.session_state.pop(SAVED_OPINION_TEXT, None)
        except Exception:
            pass


def _persist_speed_inputs_from_widgets() -> None:
    ss = st.session_state
    mapping = (
        ("speed_scope_sel", PERSISTED_SPEED_SCOPE),
        ("speed_p1_limit", PERSISTED_SPEED_P1_LIMIT),
        ("speed_p1_actual", PERSISTED_SPEED_P1_ACTUAL),
        ("speed_p1_proof", PERSISTED_SPEED_P1_PROOF),
        ("speed_p2_limit", PERSISTED_SPEED_P2_LIMIT),
        ("speed_p2_actual", PERSISTED_SPEED_P2_ACTUAL),
        ("speed_p2_proof", PERSISTED_SPEED_P2_PROOF),
    )
    for widget, shadow in mapping:
        if widget in ss:
            ss[shadow] = ss.get(widget)


def _on_speed_inputs_change() -> None:
    _persist_speed_inputs_from_widgets()


def _on_taaddi_mode_change() -> None:
    st.session_state[PERSISTED_TAADDI_MODE] = st.session_state.get("taaddi_mode_sel")
    st.session_state[PERSISTED_TAADDI_MODE_MANUAL] = True


def _on_taaddi_text_change() -> None:
    st.session_state[PERSISTED_TAADDI_TEXT] = str(st.session_state.get("taaddi_conclusion_ta") or "")
    st.session_state[PERSISTED_TAADDI_TEXT_MANUAL] = True


def _prime_shadow_widget(widget: str, shadow: str, default):
    if widget not in st.session_state:
        stored = st.session_state.get(shadow, default)
        st.session_state[widget] = default if stored is None else stored


def _speed_slot_caption(idx: int) -> str:
    limit, actual, _proof = _speed_slot_values(idx)
    band = _match_speed_band(limit, actual)
    who = "الطرف الأول" if idx == 1 else "الطرف الثاني"
    if not band:
        return f"{who}: أدخل السرعة النظامية وسرعة المركبة لاحتساب الفرق."
    if not band.get("para"):
        return (
            f"{who}: الفرق {band['excess']} كم/س على طريق {band['limit']} كم/س — "
            "لم يبلغ أول شريحة في الجدول، فلا يُدرج بند سرعة."
        )
    ceiling_note = "بلغ سقف التعدي والتفريط" if band.get("over_ceiling") else f"دون سقف التعدي ({band['ceiling']} كم/س)"
    return (
        f"{who}: الفرق {band['excess']} كم/س — جدول ({band['table']}) — الفقرة ({band['para']}) — {ceiling_note}."
    )


def _render_speed_taaddi_card() -> None:
    """بطاقة ثابتة تحت أسباب الإدانة. القيم في مفاتيح الظل لا في مفاتيح الودجات."""
    ss = st.session_state
    ss.setdefault(PERSISTED_SPEED_SCOPE, SPEED_SCOPE_NONE)
    ss.setdefault(PERSISTED_SPEED_P1_PROOF, SPEED_PROOF_STATEMENT)
    ss.setdefault(PERSISTED_SPEED_P2_PROOF, SPEED_PROOF_STATEMENT)
    if not ss.get(PERSISTED_TAADDI_MODE_MANUAL):
        ss[PERSISTED_TAADDI_MODE] = _suggest_taaddi_mode()
    elif ss.get(PERSISTED_TAADDI_MODE) not in TAADDI_MODE_OPTIONS:
        ss[PERSISTED_TAADDI_MODE] = TAADDI_ABSENT if _accident_is_casualty() else TAADDI_HIDDEN
    _prime_shadow_widget("speed_scope_sel", PERSISTED_SPEED_SCOPE, SPEED_SCOPE_NONE)
    _speed_scope_options = list(SPEED_SCOPE_OPTIONS)
    if _is_single_independent_liability_case():
        _speed_scope_options = [SPEED_SCOPE_NONE, SPEED_SCOPE_P1]
        _speed_scope_now = str(ss.get("speed_scope_sel") or ss.get(PERSISTED_SPEED_SCOPE) or SPEED_SCOPE_NONE)
        if _speed_scope_now not in _speed_scope_options:
            _speed_scope_now = SPEED_SCOPE_P1 if _speed_scope_now == SPEED_SCOPE_BOTH else SPEED_SCOPE_NONE
            ss["speed_scope_sel"] = _speed_scope_now
            ss[PERSISTED_SPEED_SCOPE] = _speed_scope_now
    _refresh_taaddi_autotext()
    if not ss.get(PERSISTED_TAADDI_MODE_MANUAL):
        ss["taaddi_mode_sel"] = ss.get(PERSISTED_TAADDI_MODE) or TAADDI_HIDDEN
    else:
        _prime_shadow_widget("taaddi_mode_sel", PERSISTED_TAADDI_MODE, ss.get(PERSISTED_TAADDI_MODE) or TAADDI_HIDDEN)
    with st.container(border=True):
        st.markdown("##### ⚖️ قاعدة السرعة والتكييف النظامي للتعدي والتفريط (المادة 62)")
        st.caption("جزء أ — إثبات السرعة المحددة والفعلية (اختياري لكل طرف)")
        st.selectbox(
            "الطرف الذي سُجّل عليه تجاوز سرعة",
            options=_speed_scope_options,
            key="speed_scope_sel",
            on_change=_on_speed_inputs_change,
        )
        scope = str(ss.get("speed_scope_sel") or SPEED_SCOPE_NONE)
        if scope in (SPEED_SCOPE_P1, SPEED_SCOPE_BOTH):
            _prime_shadow_widget("speed_p1_limit", PERSISTED_SPEED_P1_LIMIT, 0)
            _prime_shadow_widget("speed_p1_actual", PERSISTED_SPEED_P1_ACTUAL, 0)
            _prime_shadow_widget("speed_p1_proof", PERSISTED_SPEED_P1_PROOF, SPEED_PROOF_STATEMENT)
            c1, c2, c3 = st.columns(3)
            c1.number_input("سرعة طريق الطرف الأول (كم/س)", min_value=0, max_value=400, step=1, key="speed_p1_limit", on_change=_on_speed_inputs_change)
            c2.number_input("سرعة مركبة الطرف الأول (كم/س)", min_value=0, max_value=400, step=1, key="speed_p1_actual", on_change=_on_speed_inputs_change)
            c3.selectbox("مستند الإثبات — الطرف الأول", options=list(SPEED_PROOF_OPTIONS), key="speed_p1_proof", on_change=_on_speed_inputs_change)
            st.caption(_speed_slot_caption(1))
        if scope in (SPEED_SCOPE_P2, SPEED_SCOPE_BOTH):
            _prime_shadow_widget("speed_p2_limit", PERSISTED_SPEED_P2_LIMIT, 0)
            _prime_shadow_widget("speed_p2_actual", PERSISTED_SPEED_P2_ACTUAL, 0)
            _prime_shadow_widget("speed_p2_proof", PERSISTED_SPEED_P2_PROOF, SPEED_PROOF_STATEMENT)
            c1, c2, c3 = st.columns(3)
            c1.number_input("سرعة طريق الطرف الثاني (كم/س)", min_value=0, max_value=400, step=1, key="speed_p2_limit", on_change=_on_speed_inputs_change)
            c2.number_input("سرعة مركبة الطرف الثاني (كم/س)", min_value=0, max_value=400, step=1, key="speed_p2_actual", on_change=_on_speed_inputs_change)
            c3.selectbox("مستند الإثبات — الطرف الثاني", options=list(SPEED_PROOF_OPTIONS), key="speed_p2_proof", on_change=_on_speed_inputs_change)
            st.caption(_speed_slot_caption(2))
        st.caption("جزء ب — قاعدة خاتمة التعدي والتفريط (المادة 62 واللائحة 62/1)")
        mode_col, auto_col = st.columns([4, 1.2])
        mode_col.selectbox(
            "حالة التعدي والتفريط",
            options=list(TAADDI_MODE_OPTIONS),
            key="taaddi_mode_sel",
            on_change=_on_taaddi_mode_change,
        )
        with auto_col:
            st.caption(" ")
            if st.button("اقتراح تلقائي", key="taaddi_mode_auto", use_container_width=True):
                ss[PERSISTED_TAADDI_MODE_MANUAL] = False
                ss[PERSISTED_TAADDI_TEXT_MANUAL] = False
                ss.pop("taaddi_mode_sel", None)
                ss.pop("taaddi_conclusion_ta", None)
                st.rerun()
        mode_now = str(ss.get("taaddi_mode_sel") or "")
        if mode_now != TAADDI_HIDDEN:
            if not ss.get(PERSISTED_TAADDI_TEXT_MANUAL):
                ss["taaddi_conclusion_ta"] = str(ss.get(PERSISTED_TAADDI_TEXT) or "")
            else:
                _prime_shadow_widget("taaddi_conclusion_ta", PERSISTED_TAADDI_TEXT, ss.get(PERSISTED_TAADDI_TEXT) or "")
            st.text_area(
                "خاتمة التكييف النظامي (تُطبع أسفل صندوق الرأي والمسؤولية)",
                key="taaddi_conclusion_ta",
                height=150,
                on_change=_on_taaddi_text_change,
            )
            if ss.get(PERSISTED_TAADDI_TEXT_MANUAL):
                st.caption("🔒 الخاتمة معدّلة يدوياً ولن تُستبدل حتى تضغط «اقتراح تلقائي».")
    _persist_speed_inputs_from_widgets()
    if "taaddi_mode_sel" in ss:
        ss[PERSISTED_TAADDI_MODE] = ss.get("taaddi_mode_sel")
    if "taaddi_conclusion_ta" in ss and ss.get(PERSISTED_TAADDI_TEXT_MANUAL):
        ss[PERSISTED_TAADDI_TEXT] = str(ss.get("taaddi_conclusion_ta") or "")


def _taaddi_closing_html() -> str:
    mode = str(st.session_state.get(PERSISTED_TAADDI_MODE) or "")
    if mode not in (TAADDI_ABSENT, TAADDI_ESTABLISHED):
        return ""
    if st.session_state.get(PERSISTED_TAADDI_TEXT_MANUAL):
        text = str(st.session_state.get(PERSISTED_TAADDI_TEXT) or "").strip()
    else:
        text = _build_taaddi_conclusion(mode).strip()
        st.session_state[PERSISTED_TAADDI_TEXT] = text
    if not text:
        return ""
    safe = html.escape(text).replace("\n", "<br>")
    return (
        "<hr class='liability-taaddi-rule' style='border:0;border-top:1px solid #94a3b8;margin:16px 0 10px;' />"
        f"<div class='liability-taaddi-close' style='font-size:13px;line-height:1.9;color:#1e293b;'>{safe}</div>"
    )


def _write_araq_speed_defaults() -> None:
    st.session_state[PERSISTED_SPEED_SCOPE] = SPEED_SCOPE_P2
    st.session_state[PERSISTED_SPEED_P2_LIMIT] = 80
    st.session_state[PERSISTED_SPEED_P2_ACTUAL] = 120
    st.session_state[PERSISTED_SPEED_P2_PROOF] = SPEED_PROOF_STATEMENT
    st.session_state[PERSISTED_TAADDI_MODE_MANUAL] = False
    st.session_state[PERSISTED_TAADDI_TEXT_MANUAL] = False
    st.session_state[PERSISTED_TAADDI_MODE] = TAADDI_ABSENT
    st.session_state[PERSISTED_TAADDI_TEXT] = _build_taaddi_conclusion(TAADDI_ABSENT)


def _maybe_apply_araq_speed_rule() -> None:
    """مرة واحدة على حادث طريق عرق الحالي إن لم تُضبط قاعدة السرعة بعد."""
    if st.session_state.get("_araq_speed_rule_once"):
        return
    number = str(
        st.session_state.get(SAVED_ACC_NUMBER)
        or st.session_state.get("p1_acc_number")
        or ""
    ).strip()
    if number != "6003519812":
        return
    st.session_state["_araq_speed_rule_once"] = True
    if st.session_state.get(PERSISTED_SPEED_SCOPE):
        return
    _write_araq_speed_defaults()
    try:
        _sync_speed_violation_reasons()
    except Exception:
        pass


def _set_tab3_generated_text(field_id: str, generated: str) -> bool:
    """ولّد إلى saved_* فقط إن لم يكن النص مقفولاً يدوياً."""
    if _tab3_text_is_manual(field_id):
        return False
    current = _read_tab3_saved_text(field_id)
    kept = _extract_marked_block(current)
    merged = _upsert_marked_block(str(generated or ""), kept)
    _write_tab3_saved_text(field_id, merged, mark_manual=False)
    return True


def compute_tab3_content_fingerprint() -> tuple:
    """بصمة المواد + القرائن + النسب — إعادة توليد كيفية الوقوع والرأي فقط عند تغيّرها."""
    articles = tuple(st.session_state.get("selected_articles") or [])
    try:
        findings = json.dumps(
            st.session_state.get("video_findings") or [],
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
    except Exception:
        findings = str(st.session_state.get("video_findings") or [])
    evidence = (
        str(st.session_state.get("has_video") or ""),
        findings,
        str(st.session_state.get("video_injected_text") or ""),
        str(st.session_state.get("video_timestamp") or ""),
        str(st.session_state.get("video_custom_notes") or ""),
    )
    ratios = (
        str(st.session_state.get(SAVED_LIABILITY_RATIO_SELECT) or st.session_state.get("liability_ratio_select") or ""),
        int(st.session_state.get("p1_ratio") or 0),
        int(st.session_state.get("p2_ratio") or 0),
        bool(st.session_state.get(LIABILITY_RATIO_IS_MANUAL)),
    )
    return (articles, evidence, ratios)


def compute_results_data_fingerprint() -> tuple:
    """بصمة بيانات الأطراف/المركبات والبنود الإضافية لتوليد نتائج الحادث."""
    parties = st.session_state.get("parties") or []
    vehicles = st.session_state.get("vehicles") or []
    party_sig = tuple(
        (
            str(p.get("الطرف") or ""),
            str(p.get("الاسم") or ""),
            str(p.get("المشاركة") or ""),
            str(p.get("الحالة") or ""),
            str(st.session_state.get(f"party_role_title_{idx}") or ""),
        )
        for idx, p in enumerate(parties, start=1)
        if isinstance(p, dict)
    )
    vehicle_sig = tuple(
        (
            str(v.get("الطرف") or ""),
            str(v.get("نوع المركبة") or ""),
            str(v.get("رقم اللوحة") or ""),
            str(v.get("الرقم التسلسلي") or ""),
            str(v.get("التأمين") or ""),
            _normalize_vehicle_ownership(v.get("ملكية المركبة")),
        )
        for v in vehicles
        if isinstance(v, dict)
    )
    extras = (
        bool(st.session_state.get(SAVED_HAS_ANIMALS)),
        str(st.session_state.get(SAVED_ANIMALS_DESC) or "").strip(),
        bool(st.session_state.get(SAVED_HAS_PROP)),
        str(st.session_state.get(SAVED_PROP_DESC) or "").strip(),
    )
    companion_map = st.session_state.get(COMPANION_VEHICLE_MAP_KEY) or {}
    companion_sig = tuple(sorted((str(key), str(value)) for key, value in companion_map.items())) if isinstance(companion_map, dict) else ()
    return (party_sig, vehicle_sig, extras, companion_sig)


COMPANION_VEHICLE_MAP_KEY = "_persisted_companion_vehicles"


def _is_companion_role(role) -> bool:
    text = _clean_party_text(role)
    if not text or "مشاة" in text or "عابر" in text:
        return False
    return "مرافق" in text or "راكب" in text


def _actual_driver_vehicle_choices(parties=None) -> list:
    """المركبات الفعلية = صفوف السائقين فقط، بالترتيب، بلا ربط برقم صف الطرف."""
    parties = list(parties if parties is not None else (st.session_state.get("parties") or []))
    drivers = [p for p in parties if isinstance(p, dict) and not _is_non_driver_role(p.get("المشاركة"))]
    choices = []
    for index, _driver in enumerate(drivers, start=1):
        ordinal = _VEHICLE_ORDINALS_AR.get(index, str(index))
        choices.append((index, f"المركبة {ordinal}"))
    if not choices:
        choices.append((1, "المركبة الأولى"))
    return choices


def _remember_companion_vehicle(party_row: dict, ordinal: int, parties=None) -> None:
    saved = dict(st.session_state.get(COMPANION_VEHICLE_MAP_KEY) or {})
    label = _canonical_party_label((party_row or {}).get("الطرف")) or str((party_row or {}).get("الطرف") or "").strip()
    name = str((party_row or {}).get("الاسم") or "").strip()
    choices = _actual_driver_vehicle_choices(parties)
    valid = {number for number, _label in choices}
    try:
        number = int(ordinal)
    except (TypeError, ValueError):
        number = 1
    if number not in valid:
        number = 1 if 1 in valid else choices[0][0]
    if label:
        saved[label] = number
    if name:
        saved[name] = number
    st.session_state[COMPANION_VEHICLE_MAP_KEY] = saved


def _lookup_companion_vehicle_ordinal(party_row: dict, parties=None) -> int:
    choices = _actual_driver_vehicle_choices(parties)
    valid = {number for number, _label in choices}
    saved = st.session_state.get(COMPANION_VEHICLE_MAP_KEY) or {}
    if not isinstance(saved, dict):
        saved = {}
    label = _canonical_party_label((party_row or {}).get("الطرف")) or str((party_row or {}).get("الطرف") or "").strip()
    name = str((party_row or {}).get("الاسم") or "").strip()
    raw = saved.get(label) if label else None
    if raw is None and name:
        raw = saved.get(name)
    try:
        number = int(raw)
    except (TypeError, ValueError):
        number = 1
    if number not in valid:
        number = 1 if 1 in valid else choices[0][0]
    return number


def _vehicle_ordinal_for_party_row(party_row: dict, parties=None) -> int:
    """رقم المركبة من السائقين فقط. المرافق يتبع مركبته المحفوظة، والمشاة بلا مركبة."""
    parties = list(parties if parties is not None else (st.session_state.get("parties") or []))
    role = str((party_row or {}).get("المشاركة") or "")
    if _is_pedestrian_party(party_row) or "مشاة" in role or "عابر" in role:
        return 0
    if _is_companion_role(role):
        return _lookup_companion_vehicle_ordinal(party_row, parties)
    party_label = _canonical_party_label((party_row or {}).get("الطرف")) or str((party_row or {}).get("الطرف") or "").strip()
    drivers = [p for p in parties if isinstance(p, dict) and not _is_non_driver_role(p.get("المشاركة"))]
    for index, driver in enumerate(drivers, start=1):
        if driver is party_row:
            return index
        driver_label = _canonical_party_label(driver.get("الطرف")) or str(driver.get("الطرف") or "").strip()
        if party_label and driver_label == party_label:
            return index
    return 1


def _party_result_role_name(party_index: int, party_row: dict) -> str:
    """صفة النتيجة من مركبة السائق أو مركبة المرافق المختارة، لا من رقم صف الطرف."""
    name = str(party_row.get("الاسم") or "").strip()
    participation = str(party_row.get("المشاركة") or "").strip()
    parties = list(st.session_state.get("parties") or [])
    if _is_pedestrian_party(party_row) or "مشاة" in participation or "عابر" in participation:
        return f"(مشاة) / {name}" if name else "(مشاة)"
    veh_ord = _vehicle_ordinal_for_party_row(party_row, parties)
    if veh_ord <= 0:
        return f"(مشاة) / {name}" if name else "(مشاة)"
    ord_ar = _VEHICLE_ORDINALS_AR.get(int(veh_ord) or 1, str(veh_ord))
    if _is_companion_role(participation):
        kind = "راكب" if "راكب" in participation and "مرافق" not in participation else "مرافق"
        role = f"{kind} المركبة {ord_ar}"
    else:
        party_label = _canonical_party_label(party_row.get("الطرف")) or str(party_row.get("الطرف") or "").strip()
        veh_type = ""
        for vehicle in (st.session_state.get("vehicles") or []):
            if isinstance(vehicle, dict) and _canonical_party_label(vehicle.get("الطرف")) == party_label:
                veh_type = _clean_title_fragment(vehicle.get("نوع المركبة"))
                break
        role = f"قائد المركبة {ord_ar}"
        if veh_type:
            role += f" ({veh_type})"
    if name and name not in role:
        return f"{role} / {name}"
    return role


def _render_companion_vehicle_pickers(rows) -> None:
    """قائمة المركبة التابعة لكل مرافق/راكب. القيمة في مفتاح دائم خارج ودجت الصفحة."""
    companions = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if _is_companion_role(row.get("المشاركة")):
            companions.append(row)
    if not companions:
        return
    choices = _actual_driver_vehicle_choices(rows)
    labels = [label for _number, label in choices]
    by_label = {label: number for number, label in choices}
    st.markdown("##### المرافق تابع لأي مركبة؟")
    for row in companions:
        label = _canonical_party_label(row.get("الطرف")) or str(row.get("الطرف") or "طرف").strip()
        name = str(row.get("الاسم") or "").strip() or label
        ordinal = _lookup_companion_vehicle_ordinal(row, rows)
        current = next((text for number, text in choices if number == ordinal), labels[0])
        widget_key = "companion_vehicle_choice_" + re.sub(r"\s+", "_", label)
        if widget_key not in st.session_state or st.session_state.get(widget_key) not in labels:
            st.session_state[widget_key] = current if current in labels else labels[0]
        selected = st.selectbox(
            f"{name} — المرافق تابع لأي مركبة؟",
            options=labels,
            key=widget_key,
        )
        _remember_companion_vehicle(row, by_label.get(selected, 1), rows)


def _render_vehicle_owner_fields(vehicles) -> None:
    """حقول اختيارية لمالك المركبة عندما يكون السائق غير المالك — تُحفظ في مفتاح ظل دائم."""
    rows = [v for v in (vehicles or []) if isinstance(v, dict)]
    non_owners = []
    for index, veh in enumerate(rows, start=1):
        ownership = _normalize_vehicle_ownership(veh.get("ملكية المركبة"))
        if ownership == OWNERSHIP_DRIVER_NOT_OWNER:
            non_owners.append((index, veh))
    if not non_owners:
        _remember_vehicle_ownership_rows(rows)
        return
    st.markdown("##### بيانات مالك المركبة (اختياري — عندما يكون السائق غير المالك)")
    saved = dict(st.session_state.get(PERSISTED_VEHICLE_OWNERSHIP) or {})
    if not isinstance(saved, dict):
        saved = {}
    for index, veh in non_owners:
        label = _canonical_party_label(veh.get("الطرف")) or _PARTY_LABELS.get(index, f"الطرف {index}")
        entry = dict(saved.get(label) or {})
        safe = re.sub(r"\s+", "_", label) or str(index)
        name_key = f"veh_owner_name_{safe}"
        id_key = f"veh_owner_id_{safe}"
        auth_key = f"veh_owner_auth_{safe}"
        if name_key not in st.session_state:
            st.session_state[name_key] = str(entry.get("owner_name") or "")
        if id_key not in st.session_state:
            st.session_state[id_key] = str(entry.get("owner_id") or "")
        if auth_key not in st.session_state or st.session_state.get(auth_key) not in OWNER_AUTH_OPTIONS:
            auth_val = str(entry.get("authorization") or OWNER_AUTH_NONE)
            st.session_state[auth_key] = auth_val if auth_val in OWNER_AUTH_OPTIONS else OWNER_AUTH_NONE
        st.caption(f"{label} — السائق غير المالك")
        c1, c2, c3 = st.columns([1.4, 1.2, 1.2])
        with c1:
            owner_name = st.text_input(
                "اسم مالك المركبة (اختياري)",
                key=name_key,
            )
        with c2:
            owner_id = st.text_input(
                "هوية مالك المركبة (اختياري)",
                key=id_key,
            )
        with c3:
            authorization = st.selectbox(
                "حالة التفويض",
                options=OWNER_AUTH_OPTIONS,
                key=auth_key,
            )
        saved[label] = {
            "ownership": OWNERSHIP_DRIVER_NOT_OWNER,
            "owner_name": str(owner_name or "").strip(),
            "owner_id": str(owner_id or "").strip(),
            "authorization": authorization if authorization in OWNER_AUTH_OPTIONS else OWNER_AUTH_NONE,
        }
        veh["ملكية المركبة"] = OWNERSHIP_DRIVER_NOT_OWNER
    for index, veh in enumerate(rows, start=1):
        label = _canonical_party_label(veh.get("الطرف")) or _PARTY_LABELS.get(index, f"الطرف {index}")
        ownership = _normalize_vehicle_ownership(veh.get("ملكية المركبة"))
        veh["ملكية المركبة"] = ownership
        if ownership == OWNERSHIP_DRIVER_IS_OWNER:
            saved[label] = {
                "ownership": ownership,
                "owner_name": "",
                "owner_id": "",
                "authorization": OWNER_AUTH_NONE,
            }
    st.session_state[PERSISTED_VEHICLE_OWNERSHIP] = saved
    if isinstance(st.session_state.get("vehicles"), list):
        for src, dst in zip(rows, st.session_state.vehicles):
            if isinstance(src, dict) and isinstance(dst, dict) and "ملكية المركبة" in src:
                dst["ملكية المركبة"] = src.get("ملكية المركبة")


def _strip_results_lead_in(text: str) -> str:
    """احذف «نتج عن الحادث :» / «نتج عن الحادث:» من بداية نتائج الحادث."""
    lead_ins = ("نتج عن الحادث :", "نتج عن الحادث:")
    out_lines = []
    for line in str(text or "").split("\n"):
        stripped = line.strip()
        if stripped in lead_ins or stripped == "نتج عن الحادث":
            continue
        for prefix in lead_ins:
            if stripped.startswith(prefix):
                stripped = stripped[len(prefix):].lstrip(" \u00a0\t")
                line = stripped
                break
        out_lines.append(line)
    return "\n".join(out_lines).strip()


def _ensure_results_extras_defaults() -> None:
    """تهيئة saved_has_animals/desc وsaved_has_prop/desc مع ترحيل الودجات القديمة."""
    if SAVED_HAS_ANIMALS not in st.session_state:
        st.session_state[SAVED_HAS_ANIMALS] = bool(
            st.session_state.get("results_animal_loss_enabled") or False
        )
    if SAVED_ANIMALS_DESC not in st.session_state:
        st.session_state[SAVED_ANIMALS_DESC] = str(
            st.session_state.get("results_animal_loss_text") or ""
        )
    if SAVED_HAS_PROP not in st.session_state:
        st.session_state[SAVED_HAS_PROP] = bool(
            st.session_state.get("results_property_damage_enabled") or False
        )
    if SAVED_PROP_DESC not in st.session_state:
        st.session_state[SAVED_PROP_DESC] = str(
            st.session_state.get("results_property_damage_text") or ""
        )
    # بذر الودجات من saved_* قبل الرسم فقط إن غابت
    if "results_animal_loss_enabled" not in st.session_state:
        st.session_state["results_animal_loss_enabled"] = bool(
            st.session_state.get(SAVED_HAS_ANIMALS)
        )
    if "results_animal_loss_text" not in st.session_state:
        st.session_state["results_animal_loss_text"] = str(
            st.session_state.get(SAVED_ANIMALS_DESC) or ""
        )
    if "results_property_damage_enabled" not in st.session_state:
        st.session_state["results_property_damage_enabled"] = bool(
            st.session_state.get(SAVED_HAS_PROP)
        )
    if "results_property_damage_text" not in st.session_state:
        st.session_state["results_property_damage_text"] = str(
            st.session_state.get(SAVED_PROP_DESC) or ""
        )


def _sync_results_extras_widgets_to_saved() -> None:
    """انسخ ودجات البنود الإضافية → saved_*."""
    if "results_animal_loss_enabled" in st.session_state:
        st.session_state[SAVED_HAS_ANIMALS] = bool(
            st.session_state.get("results_animal_loss_enabled")
        )
    if "results_animal_loss_text" in st.session_state:
        st.session_state[SAVED_ANIMALS_DESC] = str(
            st.session_state.get("results_animal_loss_text") or ""
        )
    if "results_property_damage_enabled" in st.session_state:
        st.session_state[SAVED_HAS_PROP] = bool(
            st.session_state.get("results_property_damage_enabled")
        )
    if "results_property_damage_text" in st.session_state:
        st.session_state[SAVED_PROP_DESC] = str(
            st.session_state.get("results_property_damage_text") or ""
        )


def _normalize_result_item_body(line: str) -> str:
    s = str(line or "").strip()
    s = re.sub(r"^\d+\s*[-–—.)]\s*", "", s).strip()
    s = _strip_results_lead_in(s.rstrip(".")).strip()
    return s


def _parse_result_item_bodies(text: str) -> list[str]:
    bodies = []
    for raw in str(text or "").splitlines():
        body = _normalize_result_item_body(raw)
        if body:
            bodies.append(body)
    return bodies


def _format_result_item_bodies(bodies: list[str]) -> str:
    numbered = []
    for i, body in enumerate(bodies, start=1):
        clean = _normalize_result_item_body(body)
        if not clean:
            continue
        numbered.append(f"{i}- {clean}.")
    return "\n".join(numbered)


def _results_extra_match_set(kind: str, current_desc: str) -> set[str]:
    """أجسام البنود التي تُعدّ نفوقاً أو تلفيات ممتلكات (للتحديث/الحذف)."""
    if kind == "animal":
        defaults = {RESULTS_ANIMAL_DEFAULT}
        last_key = _LAST_ANIMAL_RESULT_BODY
    else:
        defaults = {RESULTS_PROP_DEFAULT}
        last_key = _LAST_PROP_RESULT_BODY
    bodies = set(defaults)
    last = st.session_state.get(last_key)
    if last:
        bodies.add(_normalize_result_item_body(str(last)))
    desc = _normalize_result_item_body(current_desc)
    if desc:
        bodies.add(desc)
    return {b for b in bodies if b}


def _looks_like_animal_result_line(body: str, match_set: set[str]) -> bool:
    b = _normalize_result_item_body(body)
    if not b:
        return False
    if b in match_set:
        return True
    if b.startswith("نفوق"):
        return True
    return ("حيوانات" in b) or ("مواشي" in b) or ("حيوان أليف" in b)


def _looks_like_prop_result_line(body: str, match_set: set[str]) -> bool:
    b = _normalize_result_item_body(body)
    if not b:
        return False
    if b in match_set:
        return True
    if b.startswith("تلفيات ممتلكات"):
        return True
    return ("ممتلكات" in b) and ("تلفيات" in b or "أتلاف" in b or "اتلاف" in b)


def _apply_results_extras_to_text(
    text: str,
    *,
    has_animals: bool,
    animals_desc: str,
    has_prop: bool,
    prop_desc: str,
) -> str:
    """إدراج/تحديث/حذف بنود النفوق والتلفيات داخل نص النتائج مع إعادة الترقيم."""
    # حافظ على كتلة القرائن المرئية إن وُجدت
    marked = ""
    try:
        marked = _extract_marked_block(text)
        base_text = _strip_marked_block(text)
    except Exception:
        base_text = str(text or "")
    animal_match = _results_extra_match_set("animal", animals_desc)
    prop_match = _results_extra_match_set("prop", prop_desc)
    kept = []
    for body in _parse_result_item_bodies(base_text):
        if body in ("[بداية القرائن المرئية]", "[نهاية القرائن المرئية]"):
            continue
        if _looks_like_animal_result_line(body, animal_match):
            continue
        if _looks_like_prop_result_line(body, prop_match):
            continue
        kept.append(body)
    if has_animals:
        animal_body = _normalize_result_item_body(animals_desc) or RESULTS_ANIMAL_DEFAULT
        kept.append(animal_body)
        st.session_state[_LAST_ANIMAL_RESULT_BODY] = animal_body
    else:
        st.session_state.pop(_LAST_ANIMAL_RESULT_BODY, None)
    if has_prop:
        prop_body = _normalize_result_item_body(prop_desc) or RESULTS_PROP_DEFAULT
        kept.append(prop_body)
        st.session_state[_LAST_PROP_RESULT_BODY] = prop_body
    else:
        st.session_state.pop(_LAST_PROP_RESULT_BODY, None)
    formatted = _format_result_item_bodies(kept)
    if marked:
        try:
            return _upsert_marked_block(formatted, marked)
        except Exception:
            return formatted
    return formatted


def patch_saved_results_extras(*, bump_rev: bool = True) -> bool:
    """حدّث saved_accident_results_text ببنود النفوق/التلفيات حتى مع is_manual."""
    _ensure_tab3_locked_text_defaults()
    _ensure_results_extras_defaults()
    has_animals = bool(st.session_state.get(SAVED_HAS_ANIMALS))
    animals_desc = str(st.session_state.get(SAVED_ANIMALS_DESC) or "")
    has_prop = bool(st.session_state.get(SAVED_HAS_PROP))
    prop_desc = str(st.session_state.get(SAVED_PROP_DESC) or "")
    current = _read_tab3_saved_text("accident_results")
    updated = _apply_results_extras_to_text(
        current,
        has_animals=has_animals,
        animals_desc=animals_desc,
        has_prop=has_prop,
        prop_desc=prop_desc,
    )
    if updated == current:
        return False
    # لا تلمس is_manual — الإدراج/التحديث/الحذف يعمل مع القفل اليدوي
    _write_tab3_saved_text("accident_results", updated, mark_manual=None)
    if bump_rev:
        _bump_tab3_text_rev("accident_results")
    return True


def _on_results_extras_change() -> None:
    """on_change: احفظ saved_* ثم رقّع نص النتائج وارفع rev."""
    _sync_results_extras_widgets_to_saved()
    patch_saved_results_extras(bump_rev=True)
    try:
        sync_permanent_form_data(reason="results_extras")
    except Exception:
        pass


def build_accident_results_text() -> str:
    """توليد نتائج الحادث من وفيات/إصابات الأطراف ثم تلفيات المركبات والبنود الإضافية."""
    _ensure_results_extras_defaults()
    lines = []
    parties = st.session_state.get("parties") or []
    for idx, party in enumerate(parties, start=1):
        if not isinstance(party, dict):
            continue
        health = str(party.get("الحالة") or "").strip()
        health_norm = health.replace("ى", "ي")
        label = _party_result_role_name(idx, party)
        if health_norm in ("متوفي", "وفاة") or "متوف" in health_norm:
            lines.append(f"وفاة {label}")
        elif health_norm in ("مصاب", "اصابة", "إصابة") or health_norm.startswith("مصاب"):
            lines.append(f"إصابة {label}")

    excluded_labels = _non_vehicle_party_labels(parties)
    vehicles = _filter_report_vehicle_records(parties, st.session_state.get("vehicles") or [])
    for idx, veh in enumerate(vehicles, start=1):
        if not isinstance(veh, dict):
            continue
        party_label = str(veh.get("الطرف") or f"الطرف {idx}").strip()
        if party_label in excluded_labels:
            continue
        party_row = _party_by_label(parties, party_label)
        if party_row and _is_fleeing_unknown_party(party_row):
            lines.append(FLEEING_DAMAGE_TEXT)
            continue
        if _is_blank_vehicle_row(veh):
            continue
        vtype = str(veh.get("نوع المركبة") or "").strip()
        plate = str(veh.get("رقم اللوحة") or "").strip()
        serial = str(veh.get("الرقم التسلسلي") or "").strip()
        item = f"تلفيات مركبة {party_label}"
        if vtype:
            item += f" ({vtype})"
        if plate:
            item += f" لوحة {plate}"
        if serial and not (vtype or plate):
            item += f" تسلسلي {serial}"
        lines.append(item)

    if st.session_state.get(SAVED_HAS_ANIMALS):
        text = str(st.session_state.get(SAVED_ANIMALS_DESC) or "").strip()
        lines.append(text or RESULTS_ANIMAL_DEFAULT)
    if st.session_state.get(SAVED_HAS_PROP):
        text = str(st.session_state.get(SAVED_PROP_DESC) or "").strip()
        lines.append(text or RESULTS_PROP_DEFAULT)

    if not lines:
        return ""
    numbered = []
    for i, line in enumerate(lines, start=1):
        clean = _strip_results_lead_in(line.rstrip(".")).strip()
        if not clean:
            continue
        numbered.append(f"{i}- {clean}.")
    return "\n".join(numbered)


def sync_permanent_form_data(reason: str = "manual") -> dict:
    """ينسخ مفاتيح التبويب 3 إلى الظل ويحفظها للقرص قبل rerun/تنقل/طباعة."""
    shadow = dict(st.session_state.get("_PERMANENT_FORM_DATA_") or {})
    for key in TAB3_PERMANENT_KEYS:
        if key in st.session_state:
            shadow[key] = _clone_form_value(st.session_state.get(key))
    shadow["_synced_reason"] = reason
    shadow["_synced_at"] = datetime.now(ZoneInfo("Asia/Riyadh")).strftime("%Y-%m-%d | %I:%M:%S %p")
    st.session_state["_PERMANENT_FORM_DATA_"] = shadow
    try:
        pf = get_permanent_form_disk()
        pf.parent.mkdir(parents=True, exist_ok=True)
        pf.write_text(
            json.dumps(shadow, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
    except OSError:
        pass
    return shadow


def reinject_permanent_form_data() -> int:
    """قبل رسم أدوات التبويب 3: أعد حقن المفاتيح الغائبة/الفارغة من الظل."""
    shadow = st.session_state.get("_PERMANENT_FORM_DATA_")
    if not isinstance(shadow, dict) or not shadow:
        pf = get_permanent_form_disk()
        if pf.is_file():
            try:
                shadow = json.loads(pf.read_text(encoding="utf-8"))
                if isinstance(shadow, dict):
                    st.session_state["_PERMANENT_FORM_DATA_"] = shadow
            except (OSError, json.JSONDecodeError, TypeError):
                shadow = {}
    if not isinstance(shadow, dict):
        return 0
    injected = 0
    locked_saved = set(TAB3_LOCKED_SAVED_KEYS)
    locked_ids = set(TAB3_LOCKED_TEXT_BY_ID.keys())
    for key in TAB3_PERMANENT_KEYS:
        if key not in shadow:
            continue
        stored = shadow.get(key)
        if _is_blank_form_value(stored):
            continue
        # نصوص مقفلة: لا تُعد الحقن إذا وُجد المفتاح أو وُسم يدوياً (المسح المقصود يبقى فارغاً)
        if key in locked_ids:
            spec = TAB3_LOCKED_TEXT_BY_ID[key]
            if st.session_state.get(spec["manual"]) or spec["saved"] in st.session_state or key in st.session_state:
                continue
        if key in locked_saved:
            if key in st.session_state:
                continue
            owner = next((sp for sp in TAB3_LOCKED_TEXT_SPECS if sp["saved"] == key), None)
            if owner and st.session_state.get(owner["manual"]):
                continue
        current = st.session_state.get(key) if key in st.session_state else None
        if key not in st.session_state or _is_blank_form_value(current):
            if not _is_assignable_data_key(key):
                continue
            try:
                if _assign_session_if_allowed(key, _clone_form_value(stored)):
                    injected += 1
            except Exception:
                continue
    return injected


def get_form_value(key: str, default=None):
    """قراءة من session مع fallback لظل _PERMANENT_FORM_DATA_ — نصوص التبويب3 من saved_*."""
    spec = TAB3_LOCKED_TEXT_BY_ID.get(key)
    if spec:
        # إن وُجد saved_* في الجلسة (حتى "") فهو المصدر — لا تُعد الملء من الظل بعد المسح اليدوي
        if spec["saved"] in st.session_state:
            return str(st.session_state.get(spec["saved"]) or "")
        if st.session_state.get(spec["manual"]):
            return str(st.session_state.get(spec["saved"]) or st.session_state.get(key) or "")
        saved_val = st.session_state.get(spec["saved"])
        if not _is_blank_form_value(saved_val):
            return saved_val
        shadow = st.session_state.get("_PERMANENT_FORM_DATA_")
        if isinstance(shadow, dict):
            sh_saved = shadow.get(spec["saved"])
            if not _is_blank_form_value(sh_saved):
                return sh_saved
            sh_legacy = shadow.get(key)
            if not _is_blank_form_value(sh_legacy):
                return sh_legacy
    # الإجراءات المتخذة: المصدر actions_final_text / saved_procedures_text حصراً
    if key in (
        SAVED_PROCEDURES_TEXT,
        ACTIONS_FINAL_TEXT,
        "actions_taken_editor",
        "final_actions_html",
        ACTIONS_TEXTAREA_WIDGET,
    ):
        if key != "final_actions_html":
            for cand in (
                st.session_state.get(ACTIONS_FINAL_TEXT),
                st.session_state.get(SAVED_PROCEDURES_TEXT),
                st.session_state.get(ACTIONS_TEXTAREA_WIDGET),
            ):
                if not _is_blank_form_value(cand):
                    return cand
            shadow = st.session_state.get("_PERMANENT_FORM_DATA_")
            if isinstance(shadow, dict):
                for sk in (ACTIONS_FINAL_TEXT, SAVED_PROCEDURES_TEXT, "actions_taken_editor"):
                    sh_proc = shadow.get(sk)
                    if not _is_blank_form_value(sh_proc):
                        return sh_proc
    if key in st.session_state and not _is_blank_form_value(st.session_state.get(key)):
        return st.session_state.get(key)
    shadow = st.session_state.get("_PERMANENT_FORM_DATA_")
    if isinstance(shadow, dict) and key in shadow and not _is_blank_form_value(shadow.get(key)):
        return shadow.get(key)
    if key in st.session_state:
        return st.session_state.get(key)
    mapped = _PERSISTED_FIELD_SOURCES.get(key)
    if mapped:
        persisted = st.session_state.get(mapped)
        if not _is_blank_form_value(persisted):
            return persisted
    return default


# مفاتيح ظل دائمة — ليست key لأي widget، لذلك لا يمسحها Streamlit عند مغادرة التبويب
PERSISTED_ACCIDENT_CLASSIFICATION = "_persisted_accident_classification"
PERSISTED_RIGHTS_STATUS = "_persisted_rights_status"
PERSISTED_SELECTED_ACTIONS = "_persisted_selected_actions"
PERSISTED_ACTIONS_FINAL_TEXT = "_persisted_actions_final_text"
PERSISTED_ACTIONS_LOCKED = "_persisted_actions_locked"
PERSISTED_ACCIDENT_RESULTS = "_persisted_accident_results"
PERSISTED_TECHNICAL_DESCRIPTION = "_persisted_technical_description"
PERSISTED_LIABILITY_RATIO = "_persisted_liability_ratio"
PERSISTED_SELECTED_ARTICLES = "_persisted_selected_articles"
PERSISTED_P1_REASONS = "_persisted_p1_reasons"
PERSISTED_P2_REASONS = "_persisted_p2_reasons"
PERSISTED_VIDEO_DOC = "_persisted_video_doc"
PERSISTED_GALLERY_PHOTOS = "_persisted_gallery_photos"
PERSISTED_SKETCH_STATE = "_persisted_sketch_state"
_PERSISTED_SHADOW_KEYS = (
    PERSISTED_ACCIDENT_CLASSIFICATION,
    PERSISTED_RIGHTS_STATUS,
    PERSISTED_SELECTED_ACTIONS,
    PERSISTED_ACTIONS_FINAL_TEXT,
    PERSISTED_ACTIONS_LOCKED,
    PERSISTED_ACCIDENT_RESULTS,
    PERSISTED_TECHNICAL_DESCRIPTION,
    PERSISTED_LIABILITY_RATIO,
    PERSISTED_SELECTED_ARTICLES,
    PERSISTED_P1_REASONS,
    PERSISTED_P2_REASONS,
    PERSISTED_VIDEO_DOC,
    PERSISTED_GALLERY_PHOTOS,
    PERSISTED_SKETCH_STATE,
)
_PERSISTED_FIELD_SOURCES = {
    "accident_nature": PERSISTED_ACCIDENT_CLASSIFICATION,
    "acc_nature_sel": PERSISTED_ACCIDENT_CLASSIFICATION,
    "rights_status": PERSISTED_RIGHTS_STATUS,
    "rights_sel": PERSISTED_RIGHTS_STATUS,
    "selected_actions_multi": PERSISTED_SELECTED_ACTIONS,
    ACTIONS_FINAL_TEXT: PERSISTED_ACTIONS_FINAL_TEXT,
    SAVED_PROCEDURES_TEXT: PERSISTED_ACTIONS_FINAL_TEXT,
    "actions_taken_editor": PERSISTED_ACTIONS_FINAL_TEXT,
    ACTIONS_TEXTAREA_WIDGET: PERSISTED_ACTIONS_FINAL_TEXT,
    "accident_results": PERSISTED_ACCIDENT_RESULTS,
    "technical_description": PERSISTED_TECHNICAL_DESCRIPTION,
    "p1_reasons": PERSISTED_P1_REASONS,
    "p2_reasons": PERSISTED_P2_REASONS,
    "liability_ratio_select": PERSISTED_LIABILITY_RATIO,
    SAVED_LIABILITY_RATIO_SELECT: PERSISTED_LIABILITY_RATIO,
    "selected_articles": PERSISTED_SELECTED_ARTICLES,
}
_PIN_EXACT_KEYS = frozenset({
    "acc_nature_sel", "acc_nature_custom", "accident_nature",
    "rights_sel", "rights_custom", "rights_status",
    "selected_actions_multi", "selected_articles", "selected_article_parties",
    ACTIONS_TEXTAREA_WIDGET, ACTIONS_FINAL_TEXT, ACTIONS_MANUAL_LOCKED,
    SAVED_PROCEDURES_TEXT, PROCEDURES_IS_MANUAL, "actions_taken_editor",
    "liability_ratio_select", SAVED_LIABILITY_RATIO_SELECT,
    "p1_title_input", "p2_role_select", "p2_custom_title", "p2_title",
    "has_video", "video_clip_count", "video_clips", "video_source", "video_clarity",
    "video_timestamp", "video_findings", "video_custom_notes", "video_injected_text",
    "auto_analyze_video", "include_sketch", "include_aerial", "report_media_mode",
    "aerial_place", "studio_layout_mode", "_studio_layout_mode",
    "gallery_photos", "accident_photos_data",
    "include_sketch_choice_tab4", "include_sketch_choice_tab5",
    "criminal_participating_agency", "criminal_escaped_vehicles",
    "criminal_shots_fired", "criminal_contraband_found",
    "technical_description", "accident_results", "p1_reasons", "p2_reasons",
    "parties", "vehicles", "active_tab", "liability_html",
})
EXPLICIT_DATA_KEYS = frozenset(
    key for key in (
        *ALL_PAGE1_DEFAULTS.keys(),
        *DEFAULT_REPORT_STATE.keys(),
        *TAB3_PERMANENT_KEYS,
        *PAGE1_EXTRA_SYNC_KEYS,
        *RESULTS_EXTRA_SAVED_KEYS,
        *PROCEDURES_PERSIST_KEYS,
        *_PIN_EXACT_KEYS,
        SAVED_ACC_NUMBER,
        SAVED_ACC_LOCATION,
        SAVED_ACC_CAUSE,
        "hijri_date",
        "hijri_manual_date",
        "p1_acc_date",
        "p1_acc_time",
        "parties",
        "vehicles",
        "active_tab",
        "last_saved_time",
        "last_saved_at",
        "acc_loc_value",
        "p1_ratio",
        "p2_ratio",
        COMPANION_VEHICLE_MAP_KEY,
        PERSISTED_VEHICLE_OWNERSHIP,
        DELETED_VEHICLE_LABELS_KEY,
        "_p1_vault",
        "page1_data",
        "_PERMANENT_FORM_DATA_",
        "officer_1_name",
        "officer_1_rank",
        "officer_2_name",
        "officer_2_rank",
        "manager_name",
        "manager_rank",
        "manager_title",
        "officer_report_title",
        "supervisor_report_title",
        "manager_report_title",
        "show_mubasher",
        "show_mushrif",
        "show_mudir",
        "aerial_data_url",
        "aerial_sketch_data_url",
        "sketch_data_url",
        "saved_asphalt_state",
        "_saved_asphalt_state",
        "_saved_satellite_state",
        "has_aerial_image",
        "has_sketch_image",
        "satellite_img_b64",
        "uploaded_ids",
        "processed_file_keys",
        "sig_base64",
        "sketch_road_name",
        "gallery_photos",
        "accident_photos_data",
        SAVED_OPINION_TEXT,
    )
    if key
    and key != "confirm_clear"
    and not _is_widget_control_key(key)
)
_SKETCH_SHADOW_FIELDS = (
    "include_sketch", "include_aerial", "report_media_mode",
    "_studio_layout_mode", "studio_layout_mode", "aerial_place",
    "saved_satellite_state", "_saved_satellite_state", "_omit_sketch_page",
    "include_sketch_choice_tab4", "include_sketch_choice_tab5",
)
_VIDEO_SHADOW_FIELDS = (
    "has_video", "video_clip_count", "video_clips", "video_source", "video_clarity",
    "video_timestamp", "video_findings", "video_custom_notes", "video_injected_text",
    "auto_analyze_video",
)
EXPLICIT_DATA_KEYS = EXPLICIT_DATA_KEYS | frozenset(
    key for key in (*_SKETCH_SHADOW_FIELDS, *_VIDEO_SHADOW_FIELDS)
    if key and not _is_widget_control_key(key)
)


def _actions_text_is_locked() -> bool:
    return bool(st.session_state.get(PERSISTED_ACTIONS_LOCKED)) or _procedures_is_manual()


def _pin_tab_widget_keys() -> None:
    """ثبّت القائمة البيضاء ومفاتيح الظل فقط. لا تمر على كل session_state لإعادة إسنادها."""
    for key in EXPLICIT_DATA_KEYS:
        if key in st.session_state:
            _assign_session_if_allowed(key, st.session_state.get(key))
    for key in tuple(st.session_state.keys()):
        name = str(key)
        if name.startswith("_persisted_") and _is_assignable_data_key(name):
            _assign_session_if_allowed(name, st.session_state.get(name))


def _capture_persisted_tab_fields() -> None:
    """انسخ آخر قيم ظاهرة إلى مفاتيح الظل. لا تستبدل نصاً مقفلاً إن كان ودجت الإجراءات غير معروض."""
    ss = st.session_state
    if "acc_nature_sel" in ss or "accident_nature" in ss:
        nature = str(ss.get("accident_nature") or ss.get("acc_nature_sel") or "").strip()
        if nature and nature != "تحديد تصنيف مخصص":
            ss[PERSISTED_ACCIDENT_CLASSIFICATION] = nature
        elif nature == "تحديد تصنيف مخصص":
            custom = str(ss.get("acc_nature_custom") or "").strip()
            ss[PERSISTED_ACCIDENT_CLASSIFICATION] = custom or nature
    if "rights_sel" in ss or "rights_status" in ss:
        rights = str(ss.get("rights_status") or ss.get("rights_sel") or "").strip()
        if rights == RIGHTS_CUSTOM_OPTION:
            rights = str(ss.get("rights_custom") or "").strip() or rights
        if rights:
            ss[PERSISTED_RIGHTS_STATUS] = rights
    if isinstance(ss.get("selected_actions_multi"), list) and "selected_actions_multi" in ss:
        ss[PERSISTED_SELECTED_ACTIONS] = list(ss.get("selected_actions_multi") or [])
    widget_open = ACTIONS_TEXTAREA_WIDGET in ss
    if widget_open or not ss.get(PERSISTED_ACTIONS_LOCKED):
        if ACTIONS_FINAL_TEXT in ss or SAVED_PROCEDURES_TEXT in ss:
            ss[PERSISTED_ACTIONS_FINAL_TEXT] = str(
                ss.get(ACTIONS_FINAL_TEXT) if ACTIONS_FINAL_TEXT in ss else ss.get(SAVED_PROCEDURES_TEXT) or ""
            )
    if ACTIONS_MANUAL_LOCKED in ss or PROCEDURES_IS_MANUAL in ss:
        ss[PERSISTED_ACTIONS_LOCKED] = bool(ss.get(ACTIONS_MANUAL_LOCKED) or ss.get(PROCEDURES_IS_MANUAL))
    for field_id, saved_key, legacy_key, shadow_key in (
        ("accident_results", "saved_accident_results_text", "accident_results", PERSISTED_ACCIDENT_RESULTS),
        ("technical_description", "saved_technical_description_text", "technical_description", PERSISTED_TECHNICAL_DESCRIPTION),
        ("p1_reasons", "saved_p1_reasons_text", "p1_reasons", PERSISTED_P1_REASONS),
        ("p2_reasons", "saved_p2_reasons_text", "p2_reasons", PERSISTED_P2_REASONS),
    ):
        if saved_key not in ss and legacy_key not in ss:
            continue
        text = str(ss.get(saved_key) if saved_key in ss else ss.get(legacy_key) or "")
        _lock_key, _cleared_key, text_key = _tab3_guard_keys(field_id)
        if ss.get(_cleared_key):
            ss[shadow_key] = ""
            if text_key:
                ss[text_key] = ""
        elif ss.get(_lock_key):
            held = str(ss.get(text_key) if text_key in ss else text)
            ss[shadow_key] = held
            if text_key:
                ss[text_key] = held
        elif text.strip():
            ss[shadow_key] = text
        else:
            ss.pop(shadow_key, None)
            if text_key and text_key != shadow_key:
                ss.pop(text_key, None)
    ratio = str(ss.get(SAVED_LIABILITY_RATIO_SELECT) or ss.get("liability_ratio_select") or "").strip()
    if ratio:
        ss[PERSISTED_LIABILITY_RATIO] = ratio
    if isinstance(ss.get("selected_articles"), list) and "selected_articles" in ss:
        ss[PERSISTED_SELECTED_ARTICLES] = list(ss.get("selected_articles") or [])
    video = dict(ss.get(PERSISTED_VIDEO_DOC) or {})
    for field in _VIDEO_SHADOW_FIELDS:
        if field in ss:
            value = ss.get(field)
            video[field] = list(value) if isinstance(value, list) else value
    if video:
        ss[PERSISTED_VIDEO_DOC] = video
    if isinstance(ss.get("gallery_photos"), list) and "gallery_photos" in ss:
        ss[PERSISTED_GALLERY_PHOTOS] = list(ss.get("gallery_photos") or [])
    sketch = dict(ss.get(PERSISTED_SKETCH_STATE) or {})
    for field in _SKETCH_SHADOW_FIELDS:
        if field in ss:
            sketch[field] = ss.get(field)
    if sketch:
        ss[PERSISTED_SKETCH_STATE] = sketch


def _restore_persisted_tab_fields() -> None:
    """أعد مفاتيح الودجات الغائبة من الظل قبل أن تُستبدل بقالب الصلح الافتراضي."""
    ss = st.session_state
    nature = str(ss.get(PERSISTED_ACCIDENT_CLASSIFICATION) or "").strip()
    if nature and "acc_nature_sel" not in ss:
        ss["acc_nature_sel"] = nature
    if nature and _is_blank_form_value(ss.get("accident_nature")):
        ss["accident_nature"] = nature
    rights = str(ss.get(PERSISTED_RIGHTS_STATUS) or "").strip()
    if rights and "rights_sel" not in ss:
        ss["rights_sel"] = rights
    if rights and _is_blank_form_value(ss.get("rights_status")):
        ss["rights_status"] = rights
    if "selected_actions_multi" not in ss and isinstance(ss.get(PERSISTED_SELECTED_ACTIONS), list):
        ss["selected_actions_multi"] = list(ss.get(PERSISTED_SELECTED_ACTIONS) or [])
    locked = bool(ss.get(PERSISTED_ACTIONS_LOCKED))
    persisted_text = ss.get(PERSISTED_ACTIONS_FINAL_TEXT)
    if locked:
        ss[ACTIONS_MANUAL_LOCKED] = True
        ss[PROCEDURES_IS_MANUAL] = True
        if persisted_text is not None and ACTIONS_TEXTAREA_WIDGET not in ss:
            text = str(persisted_text)
            ss[ACTIONS_FINAL_TEXT] = text
            ss[SAVED_PROCEDURES_TEXT] = text
            ss["actions_taken_editor"] = text
            ss[ACTIONS_TEXTAREA_WIDGET] = text
    elif persisted_text is not None and ACTIONS_TEXTAREA_WIDGET not in ss and _is_blank_form_value(ss.get(ACTIONS_FINAL_TEXT)):
        text = str(persisted_text)
        if text.strip():
            ss[ACTIONS_FINAL_TEXT] = text
            ss[SAVED_PROCEDURES_TEXT] = text
            ss["actions_taken_editor"] = text
            ss[ACTIONS_TEXTAREA_WIDGET] = text
    ratio = str(ss.get(PERSISTED_LIABILITY_RATIO) or "").strip()
    if ratio and "liability_ratio_select" not in ss:
        ss["liability_ratio_select"] = ratio
        ss[SAVED_LIABILITY_RATIO_SELECT] = ratio
    if "selected_articles" not in ss and isinstance(ss.get(PERSISTED_SELECTED_ARTICLES), list):
        ss["selected_articles"] = list(ss.get(PERSISTED_SELECTED_ARTICLES) or [])
    for field_id, saved_key, legacy_key, shadow_key in (
        ("accident_results", "saved_accident_results_text", "accident_results", PERSISTED_ACCIDENT_RESULTS),
        ("technical_description", "saved_technical_description_text", "technical_description", PERSISTED_TECHNICAL_DESCRIPTION),
        ("p1_reasons", "saved_p1_reasons_text", "p1_reasons", PERSISTED_P1_REASONS),
        ("p2_reasons", "saved_p2_reasons_text", "p2_reasons", PERSISTED_P2_REASONS),
    ):
        _lock_key, _cleared_key, text_key = _tab3_guard_keys(field_id)
        if ss.get(_cleared_key):
            if saved_key not in ss:
                ss[saved_key] = ""
                ss[legacy_key] = ""
            continue
        if ss.get(_lock_key):
            held = str(ss.get(text_key) or ss.get(shadow_key) or "")
            if saved_key not in ss or _is_blank_form_value(ss.get(saved_key)):
                ss[saved_key] = held
                ss[legacy_key] = held
            continue
        held = str(ss.get(shadow_key) or "")
        if held.strip() and saved_key not in ss:
            ss[saved_key] = held
            ss[legacy_key] = held
    video = ss.get(PERSISTED_VIDEO_DOC)
    if isinstance(video, dict):
        for field, value in video.items():
            if field not in ss and value is not None and _is_assignable_data_key(field):
                _assign_session_if_allowed(field, list(value) if isinstance(value, list) else value)
    if "gallery_photos" not in ss and isinstance(ss.get(PERSISTED_GALLERY_PHOTOS), list):
        _assign_session_if_allowed("gallery_photos", list(ss.get(PERSISTED_GALLERY_PHOTOS) or []))
        _assign_session_if_allowed("accident_photos_data", list(ss.get("gallery_photos") or []))
    sketch = ss.get(PERSISTED_SKETCH_STATE)
    if isinstance(sketch, dict):
        for field, value in sketch.items():
            if field not in ss and value is not None and _is_assignable_data_key(field):
                _assign_session_if_allowed(field, value)


def _hold_tab_fields_across_pages() -> None:
    _restore_persisted_tab_fields()
    _pin_tab_widget_keys()


def clear_permanent_form_data() -> None:
    st.session_state.pop("_PERMANENT_FORM_DATA_", None)
    try:
        pf = get_permanent_form_disk()
        if pf.is_file():
            pf.unlink()
    except OSError:
        pass


def init_and_load_state():
    if "state_initialized" in st.session_state:
        return
    draft_path = get_draft_file_path()
    if os.path.exists(draft_path):
        try:
            with open(draft_path, "r", encoding="utf-8") as draft_file:
                saved_data = json.load(draft_file)
            saved_data = _filter_loaded_mapping(saved_data)
            for key, default_val in DEFAULT_REPORT_STATE.items():
                if not _is_assignable_data_key(key):
                    continue
                _assign_session_if_allowed(key, saved_data.get(key, default_val))
            queue_load_page1_payload(saved_data)
            # استرجع الأطراف/المركبات المحفوظة يدوياً إن وُجدت
            if isinstance(saved_data.get("parties"), list):
                _assign_session_if_allowed("parties", saved_data.get("parties") or _blank_parties())
            if isinstance(saved_data.get("vehicles"), list):
                _assign_session_if_allowed("vehicles", saved_data.get("vehicles") or _blank_vehicles())
            try:
                _normalize_session_party_vehicle_tables()
            except Exception:
                pass
            # طبّق رقم/موقع/سبب على saved_acc_* فقط (لا تعيين قسري على ودجات text_input)
            for _widget_key, _saved_key in WIDGET_TO_SAVED_ACC.items():
                _top = saved_data.get(_saved_key, saved_data.get(_widget_key))
                if not _is_blank_p1_value(_top) and _is_blank_p1_value(st.session_state.get(_saved_key)):
                    _assign_session_if_allowed(_saved_key, _top)
            for _core_key in ("hijri_date", "p1_acc_date", "p1_acc_time"):
                _top = saved_data.get(_core_key)
                if not _is_blank_p1_value(_top) and _is_blank_p1_value(st.session_state.get(_core_key)):
                    _assign_session_if_allowed(_core_key, _top)
            if saved_data.get("last_saved_time"):
                _assign_session_if_allowed("last_saved_time", saved_data.get("last_saved_time"))
                _assign_session_if_allowed("last_saved_at", saved_data.get("last_saved_time"))
        except Exception:
            for key, default_val in DEFAULT_REPORT_STATE.items():
                if not _is_assignable_data_key(key):
                    continue
                try:
                    st.session_state.setdefault(key, default_val)
                except Exception:
                    continue
    else:
        for key, default_val in DEFAULT_REPORT_STATE.items():
            if not _is_assignable_data_key(key):
                continue
            try:
                st.session_state.setdefault(key, default_val)
            except Exception:
                continue
    if not isinstance(st.session_state.get("selected_articles"), list):
        st.session_state.selected_articles = []
    if not isinstance(st.session_state.get("selected_actions_multi"), list):
        st.session_state.selected_actions_multi = ["1. صلح وتنازل ميداني نهائي"]
    if not isinstance(st.session_state.get("video_findings"), list):
        st.session_state.video_findings = []
    for text_key in ("accident_results", "technical_description", "legal_opinion", "extra_procedure", "video_timestamp", "video_custom_notes", "p1_title_input", "p2_custom_title", "p1_reasons", "p2_reasons", "acc_nature_custom", "rights_custom", "actions_taken_editor"):
        if not isinstance(st.session_state.get(text_key), str):
            st.session_state[text_key] = ""
    if not isinstance(st.session_state.get("show_page_numbers"), bool):
        st.session_state.show_page_numbers = False
    if not isinstance(st.session_state.get("auto_analyze_video"), bool):
        st.session_state.auto_analyze_video = False
    _ensure_results_extras_defaults()
    _ensure_procedures_defaults()
    _migrate_saved_opinion_texts_in_session()
    if not isinstance(st.session_state.get(SAVED_HAS_ANIMALS), bool):
        st.session_state[SAVED_HAS_ANIMALS] = bool(st.session_state.get(SAVED_HAS_ANIMALS))
    if not isinstance(st.session_state.get(SAVED_HAS_PROP), bool):
        st.session_state[SAVED_HAS_PROP] = bool(st.session_state.get(SAVED_HAS_PROP))
    if not isinstance(st.session_state.get(SAVED_ANIMALS_DESC), str):
        st.session_state[SAVED_ANIMALS_DESC] = str(st.session_state.get(SAVED_ANIMALS_DESC) or "")
    if not isinstance(st.session_state.get(SAVED_PROP_DESC), str):
        st.session_state[SAVED_PROP_DESC] = str(st.session_state.get(SAVED_PROP_DESC) or "")
    if not isinstance(st.session_state.get("include_sketch"), bool):
        st.session_state.include_sketch = True
    if not isinstance(st.session_state.get("include_aerial"), bool):
        st.session_state.include_aerial = True
    if st.session_state.get("report_media_mode") not in ("كلاهما", "كروكي فقط", "جوي فقط"):
        st.session_state.report_media_mode = "كلاهما"
    if not isinstance(st.session_state.get("saved_satellite_state"), dict):
        st.session_state.saved_satellite_state = {}
    if not isinstance(st.session_state.get("aerial_sketch_data_url"), str):
        st.session_state.aerial_sketch_data_url = ""
    if not st.session_state.get("aerial_place"):
        st.session_state.aerial_place = "below"
    # مواءمة مفاتيح الجلسة القديمة مع المخزن الدائم
    if st.session_state.get("saved_satellite_state") and not st.session_state.get("_saved_satellite_state"):
        st.session_state["_saved_satellite_state"] = dict(st.session_state.get("saved_satellite_state") or {})
    if st.session_state.get("studio_layout_mode") and not st.session_state.get("_studio_layout_mode"):
        st.session_state["_studio_layout_mode"] = st.session_state.get("studio_layout_mode")
    _normalize_loaded_video_state()
    st.session_state.law_selection_sig = tuple(st.session_state.get("selected_articles") or [])
    st.session_state["state_initialized"] = True

def _extract_rows_from_editor_state(ed_val, base_rows):
    if isinstance(ed_val, pd.DataFrame):
        return _frame_records(ed_val)
    if hasattr(ed_val, "get") and not isinstance(ed_val, (pd.DataFrame, pd.Series, list, tuple, str, bytes)) and any(
        k in ed_val for k in ("edited_rows", "added_rows", "deleted_rows")
    ):
        ed, ad, dl = ed_val.get("edited_rows") or {}, ed_val.get("added_rows") or [], ed_val.get("deleted_rows") or []
        if not ed and not ad and not dl:
            return None
        rows = [dict(r) for r in (base_rows or []) if isinstance(r, dict)]
        for ik, patch in ed.items():
            if str(ik).isdigit() and int(ik) < len(rows) and isinstance(patch, dict):
                rows[int(ik)].update(patch)
        for di in sorted({int(i) for i in dl if str(i).isdigit()}, reverse=True):
            if di < len(rows):
                rows.pop(di)
        for ar in ad:
            if isinstance(ar, dict) and any(str(v or "").strip() for v in ar.values()):
                rows.append(dict(ar))
        return rows
    return None


def apply_page1_editor_deltas_to_session(write_disk: bool = False) -> None:
    """ادمج edited_rows/added_rows/deleted_rows في جداول الجلسة قبل أي حفظ."""
    party_base = st.session_state.get("parties") or st.session_state.get("p1_parties_records") or []
    vehicle_base = st.session_state.get("vehicles") or st.session_state.get("p1_vehicles_records") or []
    party_rows = _extract_rows_from_editor_state(st.session_state.get("p1_parties_editor"), party_base)
    vehicle_rows = _extract_rows_from_editor_state(st.session_state.get("p1_vehicles_editor"), vehicle_base)
    if isinstance(party_rows, list):
        cleaned, _ = _normalize_party_qualification_rows(_normalize_party_labels_list(party_rows))
        cleaned = _normalize_party_identity_rows(_normalize_party_labels_list(cleaned))
        st.session_state.parties = cleaned
        st.session_state.p1_parties_records = _clone_page1_value(cleaned)
    elif isinstance(party_base, list) and party_base:
        cleaned = _normalize_party_identity_rows(party_base)
        st.session_state.parties = cleaned
        st.session_state.p1_parties_records = _clone_page1_value(cleaned)
    if isinstance(vehicle_rows, list):
        normalized_vehicles = _normalize_vehicle_serial_rows(vehicle_rows)
        st.session_state.vehicles = normalized_vehicles
        st.session_state.p1_vehicles_records = _clone_page1_value(normalized_vehicles)
    elif isinstance(vehicle_base, list) and vehicle_base:
        normalized_vehicles = _normalize_vehicle_serial_rows(vehicle_base)
        st.session_state.vehicles = normalized_vehicles
        st.session_state.p1_vehicles_records = _clone_page1_value(normalized_vehicles)
    try:
        _mirror_page1_fields()
    except Exception:
        pass
    if write_disk:
        try:
            sync_page1_to_vault(
                extra_keys=list(PAGE1_EXTRA_SYNC_KEYS),
                write_disk=True,
                allow_blank_overwrite=True,
            )
        except Exception:
            pass


def _on_page1_tables_change() -> None:
    """احفظ الهوية والرقم التسلسلي فور مغادرة الخلية، قبل زر الاعتماد."""
    apply_page1_editor_deltas_to_session(write_disk=True)


def _flush_page1_editors_to_session() -> None:
    """اسحب آخر قيم محرري الأطراف/المركبات (DataFrame أو دلتا Streamlit) إلى الجلسة قبل الحفظ اليدوي."""
    apply_page1_editor_deltas_to_session(write_disk=False)
    ep = _extract_rows_from_editor_state(st.session_state.get("p1_parties_editor"), st.session_state.get("parties") or [])
    if ep is not None:
        rows, _ = _normalize_party_qualification_rows(_normalize_party_labels_list(ep))
        rows = _normalize_party_labels_list(rows)
        st.session_state.parties = rows
        st.session_state.p1_parties_records = _clone_page1_value(rows)
    ev = _extract_rows_from_editor_state(st.session_state.get("p1_vehicles_editor"), st.session_state.get("vehicles") or [])
    if ev is not None:
        p_now = _normalize_party_labels_list(st.session_state.get("parties") or [])
        _mark_missing_driver_vehicles_as_deleted(p_now, ev, rendered_labels=st.session_state.get("_rendered_vehicle_labels"))
        aligned = _align_vehicles_to_non_pedestrian_parties(p_now, ev, respect_deletions=True)
        ex_lbls = {_canonical_party_label(p.get("الطرف")) for p in p_now if isinstance(p, dict)}
        for _v in aligned:
            if isinstance(_v, dict) and not _is_blank_vehicle_row(_v):
                _vl = _canonical_party_label(_v.get("الطرف"))
                if _vl and _vl not in ex_lbls:
                    p_now.append(_sanitize_party_row({"الطرف": _vl, "الاسم": "", "الهوية / الإقامة": "", "الهوية": "", "المشاركة": "سائق", "الحالة": "سليم", "التأهيل": "مؤهل للقيادة"}))
                    ex_lbls.add(_vl)
        st.session_state.parties = p_now
        st.session_state.p1_parties_records = _clone_page1_value(p_now)
        st.session_state.vehicles = aligned
        st.session_state.p1_vehicles_records = _clone_page1_value(aligned)

# === تذكّر/استرجاع الكروكي والجوي (قبل مسارات الحفظ — Top-level) ===
SKETCH_DATA_URL_KEY = "sketch_data_url"
SKETCH_URI_PATH = SAVED_IMAGES_DIR / "adopted_sketch_uri.txt"
AERIAL_DATA_URL_KEY = "aerial_sketch_data_url"
AERIAL_URI_PATH = SAVED_IMAGES_DIR / "adopted_aerial_uri.txt"
AERIAL_STATE_PATH = SAVED_IMAGES_DIR / "adopted_aerial_state.json"
REPORT_MEDIA_MODE_PATH = SAVED_IMAGES_DIR / "report_media_mode.txt"
REPORT_MEDIA_OPTIONS = ("كلاهما", "كروكي فقط", "جوي فقط")
REPORT_MEDIA_MODE_KEY = "report_media_mode"
REPORT_MEDIA_MODE_UI_KEY = "report_media_mode_ui"

def _write_adopted_sketch_png(data_uri: str) -> None:
    """احفظ نسخة PNG احتياطية من الكروكي المعتمد بجانب الملف النصي."""
    image = str(data_uri or "").strip()
    if not image.startswith("data:image/") or "," not in image:
        return
    try:
        raw = base64.b64decode(image.split(",", 1)[1])
    except Exception:
        return
    if not raw:
        return
    try:
        SAVED_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        (SAVED_IMAGES_DIR / "adopted_sketch.png").write_bytes(raw)
    except OSError:
        pass


def _remember_sketch_data_url(data_uri: str, state_key: str = SKETCH_DATA_URL_KEY):
    image = str(data_uri or "").strip()
    if not image.startswith("data:image/"):
        return
    st.session_state[state_key] = image
    st.session_state[SKETCH_DATA_URL_KEY] = image
    try:
        SAVED_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        SKETCH_URI_PATH.write_text(image, encoding="utf-8")
    except OSError:
        pass
    _write_adopted_sketch_png(image)

def _load_remembered_sketch():
    current = str(st.session_state.get(SKETCH_DATA_URL_KEY) or "").strip()
    if current.startswith("data:image/"):
        return
    if not SKETCH_URI_PATH.is_file():
        return
    try:
        stored = SKETCH_URI_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return
    if stored.startswith("data:image/"):
        st.session_state[SKETCH_DATA_URL_KEY] = stored

def _clear_remembered_sketch():
    for key in (SKETCH_DATA_URL_KEY, "_saved_asphalt_state", "saved_asphalt_state", "_last_sketch_commit_ts"):
        st.session_state.pop(key, None)
    try:
        if SKETCH_URI_PATH.is_file():
            SKETCH_URI_PATH.unlink()
        adopted_png = SAVED_IMAGES_DIR / "adopted_sketch.png"
        if adopted_png.is_file():
            adopted_png.unlink()
    except OSError:
        pass

def _remember_aerial_data_url(data_uri: str, map_state=None):
    image = str(data_uri or "").strip()
    if not image.startswith("data:image/"):
        return
    st.session_state[AERIAL_DATA_URL_KEY] = image
    st.session_state["aerial_sketch_data_url"] = image
    st.session_state["include_aerial"] = True
    state = map_state if isinstance(map_state, dict) else {}
    st.session_state["_saved_satellite_state"] = dict(state)
    st.session_state["saved_satellite_state"] = dict(state)
    try:
        SAVED_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        AERIAL_URI_PATH.write_text(image, encoding="utf-8")
        AERIAL_STATE_PATH.write_text(
            json.dumps({
                "state": state,
                "aerial_place": st.session_state.get("aerial_place", "below"),
                "studio_layout_mode": st.session_state.get("_studio_layout_mode")
                    or st.session_state.get("studio_layout_mode")
                    or "🖥️ عرض مزدوج: الكروكي التفاعلي وبجانبه خريطة التصوير الجوي",
                "report_media_mode": st.session_state.get("report_media_mode", "كلاهما"),
                "include_aerial": True,
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass

def _load_remembered_aerial():
    current = str(st.session_state.get(AERIAL_DATA_URL_KEY) or st.session_state.get("aerial_sketch_data_url") or "").strip()
    restored_image = False
    if not current.startswith("data:image/") and AERIAL_URI_PATH.is_file():
        try:
            stored = AERIAL_URI_PATH.read_text(encoding="utf-8").strip()
        except OSError:
            stored = ""
        if stored.startswith("data:image/"):
            st.session_state[AERIAL_DATA_URL_KEY] = stored
            st.session_state["aerial_sketch_data_url"] = stored
            current = stored
            restored_image = True
    existing_state = st.session_state.get("_saved_satellite_state") or st.session_state.get("saved_satellite_state")
    need_meta = restored_image or not isinstance(existing_state, dict) or not existing_state
    if need_meta and AERIAL_STATE_PATH.is_file():
        try:
            meta = json.loads(AERIAL_STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError):
            meta = {}
        if isinstance(meta, dict):
            state = meta.get("state") if isinstance(meta.get("state"), dict) else {}
            if state and (not isinstance(existing_state, dict) or not existing_state):
                st.session_state["_saved_satellite_state"] = dict(state)
                st.session_state["saved_satellite_state"] = dict(state)
            # لا ت overlapping مع ودجتات الجلسة بعد تهيئتها
            if restored_image or "aerial_place_choice" not in st.session_state:
                if meta.get("aerial_place") in ("below", "beside"):
                    st.session_state["aerial_place"] = meta.get("aerial_place")
                    st.session_state["aerial_place_choice"] = (
                        "بجانب الكروكي" if meta.get("aerial_place") == "beside" else "أسفل الكروكي"
                    )
            if restored_image or "_studio_layout_mode" not in st.session_state:
                layout = str(meta.get("studio_layout_mode") or "").strip()
                if layout:
                    st.session_state["studio_layout_mode"] = layout
                    st.session_state["_studio_layout_mode"] = layout
            if restored_image or "report_media_mode" not in st.session_state:
                mode = str(meta.get("report_media_mode") or "").strip()
                if mode in ("كلاهما", "كروكي فقط", "جوي فقط"):
                    st.session_state["report_media_mode"] = mode
                    st.session_state.pop("report_media_mode_ui", None)
            if restored_image and "include_aerial" in meta:
                st.session_state["include_aerial"] = bool(meta.get("include_aerial"))
    if current.startswith("data:image/") and st.session_state.get("include_aerial") is None:
        st.session_state["include_aerial"] = True
    # استرجاع وضع العرض من الملف الدائم إن لزم
    if st.session_state.get("report_media_mode") not in ("كلاهما", "كروكي فقط", "جوي فقط"):
        try:
            if REPORT_MEDIA_MODE_PATH.is_file():
                disk_mode = REPORT_MEDIA_MODE_PATH.read_text(encoding="utf-8").strip()
                if disk_mode in ("كلاهما", "كروكي فقط", "جوي فقط"):
                    st.session_state["report_media_mode"] = disk_mode
                    st.session_state.pop("report_media_mode_ui", None)
        except OSError:
            pass

def _clear_remembered_aerial():
    for key in (
        AERIAL_DATA_URL_KEY,
        "aerial_sketch_data_url",
        "_saved_satellite_state",
        "saved_satellite_state",
        "_last_aerial_commit_ts",
    ):
        st.session_state.pop(key, None)
    st.session_state["include_aerial"] = False
    try:
        for path in (AERIAL_URI_PATH, AERIAL_STATE_PATH):
            if path.is_file():
                path.unlink()
    except OSError:
        pass

# استرجاع مبكر للكروكي/الجوي قبل أي واجهة أو حفظ
try:
    _load_remembered_sketch()
except Exception:
    pass
try:
    _load_remembered_aerial()
except Exception:
    pass

def save_current_work():
    data_to_save = {}
    # مزامنة مفاتيح العرض/الجوي قبل الحفظ اليدوي فقط
    if st.session_state.get("_studio_layout_mode"):
        _assign_session_if_allowed("studio_layout_mode", st.session_state.get("_studio_layout_mode"))
    if isinstance(st.session_state.get("_saved_satellite_state"), dict):
        _assign_session_if_allowed("saved_satellite_state", dict(st.session_state.get("_saved_satellite_state") or {}))
    if st.session_state.get("aerial_place_choice"):
        _assign_session_if_allowed(
            "aerial_place",
            "beside" if str(st.session_state.get("aerial_place_choice")).startswith("بجانب") else "below",
        )
    media_mode = st.session_state.get("report_media_mode") or "كلاهما"
    if media_mode == "كروكي فقط":
        _assign_session_if_allowed("include_sketch", True)
        _assign_session_if_allowed("include_aerial", False)
    elif media_mode == "جوي فقط":
        _assign_session_if_allowed("include_sketch", False)
        _assign_session_if_allowed("include_aerial", True)
    else:
        _assign_session_if_allowed("include_sketch", True)
        _assign_session_if_allowed("include_aerial", True)
        _assign_session_if_allowed("report_media_mode", "كلاهما")
    for key in EXPLICIT_DATA_KEYS:
        if key in ("confirm_clear", "page1_data"):
            continue
        if key in st.session_state:
            try:
                json.dumps(st.session_state[key], ensure_ascii=False, default=str)
                data_to_save[key] = st.session_state[key]
            except Exception:
                continue
    for key in tuple(st.session_state.keys()):
        name = str(key)
        if not name.startswith("_persisted_") or name in data_to_save:
            continue
        if not _is_assignable_data_key(name):
            continue
        try:
            json.dumps(st.session_state.get(name), ensure_ascii=False, default=str)
            data_to_save[name] = st.session_state.get(name)
        except Exception:
            continue
    for secret_key_name in (
        "api_key_persist",
        "api_key_persistent",
        "widget_api_key_input",
        "api_key_input",
        "api_key_widget",
        "analysis_api_key",
    ):
        data_to_save.pop(secret_key_name, None)
    # DataURL الضخم خارج JSON؛ الملفات الدائمة + الخزنة الكاملة تحتفظ به دون مسحه من الجلسة
    data_to_save.pop("aerial_sketch_data_url", None)
    data_to_save.pop("sketch_data_url", None)
    ensure_core_accident_fields_from_vault()
    page1_payload = _filter_loaded_mapping(export_page1_payload())
    data_to_save["page1_data"] = page1_payload
    # مفاتيح البيانات saved_acc_* + توافق خلفي مع p1_acc_*
    for widget_key, saved_key in WIDGET_TO_SAVED_ACC.items():
        val = _read_core_accident_value(widget_key)
        if _is_blank_p1_value(val):
            val = page1_payload.get(widget_key)
        if not _is_blank_p1_value(val):
            if _is_assignable_data_key(saved_key):
                data_to_save[saved_key] = val
            if _is_assignable_data_key(widget_key):
                data_to_save[widget_key] = val
    for key in ("hijri_date", "p1_acc_date", "p1_acc_time"):
        val = st.session_state.get(key)
        if _is_blank_p1_value(val):
            val = page1_payload.get(key)
        if not _is_blank_p1_value(val):
            data_to_save[key] = val
    aerial_img = str(st.session_state.get("aerial_sketch_data_url") or st.session_state.get("aerial_data_url") or "")
    sat_state = st.session_state.get("saved_satellite_state") or st.session_state.get("_saved_satellite_state") or {}
    if aerial_img.startswith("data:image/"):
        _remember_aerial_data_url(aerial_img, sat_state if isinstance(sat_state, dict) else {})
        data_to_save["has_aerial_image"] = True
        data_to_save["satellite_img_b64"] = True
    else:
        data_to_save["has_aerial_image"] = False
        data_to_save["satellite_img_b64"] = False
    sketch_img = str(st.session_state.get("sketch_data_url") or "")
    if sketch_img.startswith("data:image/"):
        _remember_sketch_data_url(sketch_img, "sketch_data_url")
        data_to_save["has_sketch_image"] = True
    else:
        data_to_save["has_sketch_image"] = False
    asphalt_state = st.session_state.get("_saved_asphalt_state") or st.session_state.get("saved_asphalt_state") or {}
    if isinstance(asphalt_state, dict) and asphalt_state:
        st.session_state["_saved_asphalt_state"] = dict(asphalt_state)
        st.session_state["saved_asphalt_state"] = dict(asphalt_state)
        data_to_save["saved_asphalt_state"] = {
            k: v for k, v in asphalt_state.items() if k != "image"
        }
    data_to_save["report_media_mode"] = st.session_state.get("report_media_mode", "كلاهما")
    data_to_save["include_aerial"] = bool(st.session_state.get("include_aerial", True))
    data_to_save["include_sketch"] = bool(st.session_state.get("include_sketch", True))
    data_to_save["aerial_place"] = st.session_state.get("aerial_place", "below")
    data_to_save["studio_layout_mode"] = st.session_state.get("studio_layout_mode") or st.session_state.get("_studio_layout_mode")
    data_to_save["saved_satellite_state"] = sat_state if isinstance(sat_state, dict) else {}
    # أطراف/مركبات معتمدة في الجلسة + صفوف المركبات المحذوفة يدوياً
    data_to_save["parties"] = _normalize_party_identity_rows(st.session_state.get("parties") or [])
    data_to_save["vehicles"] = _normalize_vehicle_serial_rows(st.session_state.get("vehicles") or [])
    data_to_save[DELETED_VEHICLE_LABELS_KEY] = list(_get_deleted_vehicle_labels())
    now_str = datetime.now(ZoneInfo("Asia/Riyadh")).strftime("%Y-%m-%d | %I:%M:%S %p")
    data_to_save["last_saved_time"] = now_str
    _assign_session_if_allowed("last_saved_time", now_str)
    _assign_session_if_allowed("last_saved_at", now_str)
    try:
        draft_path = get_draft_file_path(for_write=True)
        Path(draft_path).parent.mkdir(parents=True, exist_ok=True)
        with open(draft_path, "w", encoding="utf-8") as draft_file:
            json.dump(data_to_save, draft_file, ensure_ascii=False, indent=2, default=str)
        return True
    except OSError as error:
        st.error(f"حدث خطأ أثناء حفظ المسودة: {error}")
        return False

def perform_manual_save(show_toast: bool = True) -> bool:
    """مسار الحفظ اليدوي الموحّد: مزامنة المحررات → ظل التبويب3 كاملاً → مسودة + خزنة محلية."""
    try:
        _capture_persisted_tab_fields()
        _flush_page1_editors_to_session()
        ensure_core_accident_fields_from_vault()
        _mirror_page1_fields()
        # الحفظ اليدوي يسمح بالفراغ المقصود؛ الحقول الأساسية تُحقن من الخزنة قبلها إن فُرغت بالتنقل
        sync_page1_to_vault(
            extra_keys=list(PAGE1_EXTRA_SYNC_KEYS),
            write_disk=True,
            allow_blank_overwrite=True,
        )
        # زر «حفظ واعتماد البيانات» يحفظ الظل كاملاً لا وقت فقط
        sync_permanent_form_data(reason="manual_save")
        ok = save_current_work()
        if ok:
            try:
                _save_bayyinah_state()
            except Exception:
                pass
            try:
                import bayyinah_persistence as _bp
                _bp.save_full_workspace(reason="manual_save")
            except Exception:
                pass
            st.session_state["_last_persisted_stamp"] = str(st.session_state.get("last_saved_at") or "")
            st.session_state["_save_success_banner"] = st.session_state.get("last_saved_time")
            if show_toast:
                st.toast("تم حفظ جميع بيانات التقرير والصفحات بنجاح", icon="💾")
        return bool(ok)
    except Exception as error:
        st.error(f"تعذر إتمام الحفظ اليدوي: {error}")
        return False

def clear_all_work():
    capture_sidebar_before_reset()
    for draft_candidate in (get_draft_file_path(for_write=True), get_draft_file_path()):
        if os.path.exists(draft_candidate):
            try:
                os.remove(draft_candidate)
            except OSError:
                pass
    try:
        import bayyinah_persistence as _bp
        _bp.clear_full_workspace()
        st.session_state["_BAYYINAH_SKIP_AUTOSAVE_"] = True
    except Exception:
        pass
    for key, default_val in DEFAULT_REPORT_STATE.items():
        st.session_state[key] = default_val
    st.session_state.law_selection_sig = ()
    st.session_state.pop("tab3_content_fingerprint", None)
    clear_permanent_form_data()
    st.session_state["confirm_clear"] = False
    reset_page1_payload()
    st.session_state["_restore_perm_sidebar"] = True
    _clear_remembered_aerial()
    try:
        _clear_remembered_sketch()
    except Exception:
        pass
    st.session_state["_BAYYINAH_CLEAR_BROWSER_SKETCH_"] = True

@st.cache_data(show_spinner=False)
def _bayyinah_blue_styles_markup() -> str:
    return """
    <style>
    div[data-baseweb="select"] > div,
    div[data-baseweb="input"] > div,
    div[data-baseweb="textarea"] > div,
    .stTextInput input,
    .stTextArea textarea,
    .stSelectbox div[role="button"] {
        background: linear-gradient(135deg, rgba(8, 56, 114, 0.88), rgba(4, 38, 84, 0.92)) !important;
        color: #ffffff !important;
        border: 1.5px solid #00d2ff !important;
        border-radius: 10px !important;
        box-shadow: 0 0 10px rgba(0, 210, 255, 0.2) !important;
    }
    /* MultiSelect: كحلي مطفي بدون توهج (لا يشارك الحدود الفسفورية) */
    div[data-testid="stMultiSelect"] div[data-baseweb="select"] > div,
    .stMultiSelect div[role="button"],
    .stMultiSelect div[data-baseweb="select"] > div {
        background: #0a1929 !important;
        background-color: #0a1929 !important;
        background-image: none !important;
        color: #f8fafc !important;
        border: 1px solid #1e4976 !important;
        border-radius: 10px !important;
        box-shadow: none !important;
    }
    .save-bar-container,
    [class*="st-key-save-bar"] {
        background: linear-gradient(90deg, rgba(5, 45, 95, 0.95), rgba(10, 75, 145, 0.95));
        border: 1px solid #00e1ff;
        border-radius: 12px;
        padding: 12px 18px;
        margin-bottom: 18px;
        box-shadow: 0 4px 15px rgba(0, 225, 255, 0.25);
        direction: rtl;
    }
    .video-evidence-box,
    [class*="st-key-video-evidence"] {
        background: linear-gradient(135deg, rgba(6, 52, 108, 0.9), rgba(3, 33, 74, 0.95));
        border: 1.5px solid #00d4ff;
        border-radius: 14px;
        padding: 16px;
        margin: 15px 0;
        box-shadow: 0 0 18px rgba(0, 212, 255, 0.22);
        direction: rtl;
    }
    div[data-testid="stHorizontalBlock"] {
        align-items: flex-end !important;
    }
    div:has(> [data-testid="stElementContainer"] #hijri-lux-trigger) [data-testid="stPopover"] > button {
        min-height: 44px !important;
        height: 44px !important;
        max-height: 44px !important;
        margin-bottom: 0px !important;
        display: flex !important;
        align-items: center !important;
        justify-content: center !important;
    }
    div[data-testid="stElementContainer"]:has(#hijri-lux-trigger):not(:has(button)):not(:has(input)) {
        margin-bottom: -12px !important;
        padding: 0 !important;
    }
    div[data-testid="stTextInput"] div[data-baseweb="input"],
    div[data-testid="stNumberInput"] div[data-baseweb="input"],
    div[data-testid="stSelectbox"] div[data-baseweb="select"] > div,
    div[data-testid="stPopover"] > button {
        height: 44px !important;
        min-height: 44px !important;
        max-height: 44px !important;
        border-radius: 10px !important;
        border: 1.4px solid rgba(56, 189, 248, 0.55) !important;
        background-color: rgba(10, 28, 52, 0.85) !important;
        box-sizing: border-box !important;
        display: flex !important;
        align-items: center !important;
        margin: 0 !important;
    }
    div[data-testid="stWidgetLabel"] {
        min-height: 22px !important;
        margin-bottom: 6px !important;
    }
    /* وضوح الأزرار — نص أبيض على خلفية داكنة (واجهة فقط) */
    .stButton > button[kind="primary"],
    .stButton > button,
    button[kind="primary"],
    button[kind="secondary"],
    [data-testid="stBaseButton-primary"],
    [data-testid="stBaseButton-secondary"],
    [data-testid="stBaseButton-secondaryFormSubmit"],
    [data-testid="stBaseButton-primaryFormSubmit"] {
        font-weight: 800 !important;
        font-size: 15px !important;
        letter-spacing: 0.2px !important;
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
        text-shadow: 0 1px 2px rgba(0,0,0,0.45) !important;
    }
    button[kind="primary"] p,
    button[kind="primary"] span,
    button[kind="primary"] div,
    button[kind="secondary"] p,
    button[kind="secondary"] span,
    button[kind="secondary"] div,
    .stButton > button p,
    .stButton > button span,
    .stButton > button div {
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
        font-weight: 800 !important;
        text-shadow: 0 1px 2px rgba(0,0,0,0.45) !important;
    }
    
</style>
    """

def inject_bayyinah_blue_styles():
    st.markdown(_bayyinah_blue_styles_markup(), unsafe_allow_html=True)

def render_direct_print_button(
    full_report_html: str,
    label: str = "🖨️ طباعة فورية A4",
    btn_id: str = "top",
    auto_print: bool = False,
):
    """زر طباعة فوري محصن بتشفير Base64 يمنع تسرب أي وسوم أو أكواد إلى الشاشة ويعمل في أي نسبة إنجاز (0% - 100%)."""
    try:
        sync_permanent_form_data(reason="before_print")
    except Exception:
        pass
    raw_html = str(full_report_html or "")
    auto_print_addon = """
    <style>
        @page {
            size: A4 portrait;
            margin: 0;
        }
        @media print {
            button, .no-print, .print-btn, .toolbar, .bayyinah-print-bar { display: none !important; }
            html, body {
                width: 210mm !important;
                height: auto !important;
                max-height: none !important;
                margin: 0 !important;
                padding: 0 !important;
                background: #ffffff !important;
                display: block !important;
                overflow: visible !important;
                overflow-x: hidden !important;
                -webkit-print-color-adjust: exact !important;
                print-color-adjust: exact !important;
            }
            body > div:not(.bayyinah-print-bar),
            .report-viewport, .report-sheet,
            .report-wrapper, .print-container, .pages-wrapper, .preview-container {
                margin: 0 !important;
                padding: 0 !important;
                gap: 0 !important;
                border: none !important;
                box-shadow: none !important;
                background: transparent !important;
                display: block !important;
                height: auto !important;
                max-height: none !important;
                overflow: visible !important;
                width: 210mm !important;
            }
            *, *::before, *::after { box-sizing: border-box !important; }
            .a4-sheet, .page, .a4-page, .report-page {
                width: 210mm !important;
                max-width: 210mm !important;
                min-width: 210mm !important;
                height: 295mm !important;
                min-height: 295mm !important;
                max-height: 295mm !important;
                margin: 0 !important;
                padding: 7mm 11mm 6mm 11mm !important;
                box-sizing: border-box !important;
                overflow: hidden !important;
                border: none !important;
                box-shadow: none !important;
                position: relative !important;
                display: flex !important;
                flex-direction: column !important;
                justify-content: space-between !important;
                page-break-after: always !important;
                break-after: page !important;
                page-break-inside: avoid !important;
                break-inside: avoid !important;
                transform: none !important;
                flex-shrink: 0 !important;
            }
            .a4-keep-together, .liability-section {
                page-break-inside: avoid !important;
                break-inside: avoid !important;
                width: 100% !important;
                max-width: 100% !important;
            }
            .page-p2, .a4-sheet.page-p2 {
                overflow: hidden !important;
                height: 295mm !important;
                max-height: 295mm !important;
                min-height: 295mm !important;
                padding: 7mm 11mm 6mm 11mm !important;
            }
            .page-p2 .a4-keep-together,
            .page-p2 .liability-section,
            .page-p2 .p2-section {
                page-break-inside: auto !important;
                break-inside: auto !important;
            }
            .page-p2 .header-box {
                margin-bottom: 2mm !important;
            }
            .page-p2 .section-badge {
                margin: 2px auto 1px auto !important;
                padding: 2px 12px !important;
                font-size: 11px !important;
            }
            .page-p2 .box-content,
            .page-p2 .liability-box,
            .page-p2 .results-box,
            .page-p2 .how-happened-box {
                font-size: 9.4px !important;
                line-height: 1.28 !important;
                padding: 4px 8px !important;
                overflow: hidden !important;
            }
            .a4-sheet.page-p1, .page.page-p1 {
                display: flex !important;
                flex-direction: column !important;
                justify-content: space-between !important;
            }
            .page-p1 .page-1-content,
            .page-p1 .p1-body-flex {
                flex: 1 1 auto !important;
                display: flex !important;
                flex-direction: column !important;
                justify-content: space-evenly !important;
                min-height: 0 !important;
                overflow: hidden !important;
            }
            .page-p1.p1-expand-comfort table:not(.sign-table) th,
            .page-p1.p1-expand-comfort table:not(.sign-table) td {
                padding: 14px 8px !important;
                line-height: 1.75 !important;
                font-size: 13.75px !important;
            }
            .page-p1.p1-expand-comfort .section-badge {
                padding: 7px 24px !important;
                margin-bottom: 10px !important;
                font-size: 13px !important;
            }
            .page-p1.p1-expand-mid table:not(.sign-table) th,
            .page-p1.p1-expand-mid table:not(.sign-table) td {
                padding: 9px 6px !important;
                line-height: 1.5 !important;
                font-size: 12.5px !important;
            }
            .page-p1.p1-expand-tight .page-1-content,
            .page-p1.p1-expand-tight .p1-body-flex {
                justify-content: flex-start !important;
            }
            .page-p1.p1-expand-tight table:not(.sign-table) th,
            .page-p1.p1-expand-tight table:not(.sign-table) td {
                padding: 5px 5px !important;
                line-height: 1.35 !important;
                font-size: 11px !important;
            }
            .section-badge {
                page-break-after: avoid !important;
                break-after: avoid !important;
                margin: 6px auto 8px auto !important;
            }
            .section-badge + .section-badge,
            .section-badge + .badge-sub { margin-top: 10px !important; }
            .section-badge + * {
                page-break-before: avoid !important;
                break-before: avoid !important;
            }
            table:not(.sign-table), .table-scroll table:not(.sign-table) {
                table-layout: fixed !important;
                width: 100% !important;
                max-width: 100% !important;
            }
            th, td {
                white-space: normal !important;
                overflow-wrap: anywhere !important;
                word-break: break-word !important;
            }
            .official-page-footer, .header-Title, .header-box {
                width: 100% !important;
                max-width: 100% !important;
                box-sizing: border-box !important;
            }
            .official-page-footer, .official-footer, .page-footer, .footer {
                position: relative !important;
                bottom: auto !important;
                left: auto !important;
                right: auto !important;
                width: 100% !important;
                margin-top: auto !important;
                padding-top: 5mm !important;
                flex-shrink: 0 !important;
            }
            .a4-sheet:last-of-type, .page:last-of-type, .a4-page:last-of-type, .report-page:last-of-type {
                page-break-after: auto !important;
                break-after: auto !important;
            }
            .a4-sheet table:not(.sign-table), .page table:not(.sign-table), .report-page table:not(.sign-table), .a4-page table:not(.sign-table),
            .box-content {
                margin-bottom: 6px !important;
            }
            table.sign-table {
                display: table !important;
                table-layout: fixed !important;
                width: 100% !important;
                max-width: 100% !important;
                min-width: 100% !important;
                border-collapse: collapse !important;
                border-spacing: 0 !important;
                border: 1px solid #000 !important;
                box-shadow: none !important;
                outline: none !important;
                margin: 8px 0 0 0 !important;
                padding: 0 !important;
                direction: rtl !important;
            }
            table.sign-table col { width: auto !important; }
            table.sign-table thead, table.sign-table tbody { display: table-row-group !important; }
            table.sign-table tr { display: table-row !important; }
            table.sign-table th, table.sign-table td {
                display: table-cell !important;
                width: auto !important;
                padding: 8px 6px !important;
                border: 1px solid #000 !important;
                vertical-align: top !important;
                text-align: center !important;
                float: none !important;
            }
            table.sign-table th[colspan] { width: auto !important; }
            .table-scroll {
                overflow: visible !important;
                width: 100% !important;
                max-width: 100% !important;
            }
            .a4-sheet.page-p3, .page.page-p3 {
                height: auto !important;
                min-height: 295mm !important;
                max-height: none !important;
                overflow: visible !important;
            }
            .sign-block, table.sign-table {
                break-inside: avoid !important;
                page-break-inside: avoid !important;
            }
        }
        .bayyinah-print-bar {
            position: sticky; top: 0; z-index: 9999;
            background: #071528; color: #f8fafc; padding: 10px 20px;
            display: flex; justify-content: space-between; align-items: center;
            font-family: Tahoma, Arial, sans-serif; direction: rtl;
            border-bottom: 2px solid #38bdf8;
        }
        .bayyinah-print-bar button {
            background: #38bdf8; color: #031527; border: none;
            border-radius: 8px; padding: 7px 18px; font-weight: 900;
            font-size: 14px; cursor: pointer; margin-left: 8px;
        }
    
</style>
    <script>
        function bayyinahReadyThenPrint() {{
            var runBalance = (typeof autoBalanceReportPages === "function")
                ? function () {{ try {{ autoBalanceReportPages(); }} catch (eBal) {{}} }}
                : function () {{}};
            var fontsReady = (document.fonts && document.fonts.ready)
                ? document.fonts.ready.catch(function () {{}})
                : Promise.resolve();
            var imgs = Array.prototype.slice.call(document.images || []).filter(function(im) {{
                return im.getAttribute("src") && im.getAttribute("src").trim() !== "";
            }});
            var waitImgs = Promise.all(imgs.map(function(im) {{
                if (im.complete) return Promise.resolve();
                return new Promise(function(res) {{ im.onload = res; im.onerror = res; }});
            }}));
            Promise.race([
                Promise.all([fontsReady, waitImgs]),
                new Promise(function(r) {{ setTimeout(r, 1200); }})
            ]).then(function() {{
                runBalance();
                setTimeout(function() {{
                    runBalance();
                    window.focus();
                    window.print();
                }}, 220);
            }});
        }}
        window.addEventListener("load", bayyinahReadyThenPrint);
    </script>
    """
    top_bar_ui = """
    <div class="bayyinah-print-bar no-print">
        <span>🛡️ معاينة الطباعة الرسمية لمنظومة بَيِّنَة (مقاس A4 معتمد)</span>
        <div>
            <button onclick="(function(){if(typeof autoBalanceReportPages==='function'){try{autoBalanceReportPages();}catch(e){}}var fr=(document.fonts&&document.fonts.ready)?document.fonts.ready.catch(function(){}):Promise.resolve();fr.then(function(){if(typeof autoBalanceReportPages==='function'){try{autoBalanceReportPages();}catch(e2){}}window.print();});})()">🖨️ طباعة / حفظ كـ PDF</button>
            <button onclick="window.close()" style="background:#ef4444;color:#fff;">✖ إغلاق</button>
        </div>
    </div>
    """
    if "<body" in raw_html:
        body_open_end = raw_html.find(">", raw_html.find("<body"))
        printable_html = raw_html[: body_open_end + 1] + top_bar_ui + raw_html[body_open_end + 1 :]
    else:
        printable_html = top_bar_ui + raw_html
    if "</body>" in printable_html:
        printable_html = printable_html.replace("</body>", auto_print_addon + "</body>", 1)
    else:
        printable_html = printable_html + auto_print_addon
    b64_payload = base64.b64encode(printable_html.encode("utf-8")).decode("ascii")
    components.html(
        f"""
        <!DOCTYPE html>
        <html dir="rtl" lang="ar">
        <head>
        <meta charset="utf-8"/>
        <style>
            * {{ box-sizing: border-box; margin: 0; padding: 0; font-family: 'Segoe UI', Tahoma, sans-serif; }}
            html, body {{ background: transparent !important; overflow: hidden !important; width: 100%; height: 44px; }}
            .instant-print-btn {{
                width: 100%;
                height: 42px;
                background: #155e95;
                color: #ffffff !important;
                border: 1.5px solid #0f4c81;
                border-radius: 10px;
                font-size: 14px;
                font-weight: 900;
                cursor: pointer;
                display: flex;
                align-items: center;
                justify-content: center;
                gap: 6px;
                white-space: nowrap;
                box-shadow: 0 3px 10px rgba(21, 94, 149, 0.2);
                transition: 0.15s ease;
            }}
            .instant-print-btn:hover {{ filter: brightness(1.07); }}
        
</style>
        </head>
        <body>
            <button type="button" class="instant-print-btn" id="pBtn_{btn_id}" onclick="openAndPrintA4()">
                {label}
            </button>
            <script>
            const B64_REPORT = "{b64_payload}";
            function openAndPrintA4() {{
                const binStr = atob(B64_REPORT);
                const bytes = new Uint8Array(binStr.length);
                for (let i = 0; i < binStr.length; i++) {{
                    bytes[i] = binStr.charCodeAt(i);
                }}
                const blob = new Blob([bytes], {{ type: "text/html;charset=utf-8" }});
                const blobUrl = URL.createObjectURL(blob);
                const printWin = window.open(blobUrl, "_blank");
                if (!printWin) {{
                    let f = document.getElementById("fallback_print_iframe");
                    if (f) f.remove();
                    f = document.createElement("iframe");
                    f.id = "fallback_print_iframe";
                    f.style.cssText = "position:fixed;left:-9999px;top:0;width:210mm;height:295mm;border:0;";
                    f.src = blobUrl;
                    document.body.appendChild(f);
                }}
            }}
            if ({1 if auto_print else 0}) {{
                setTimeout(openAndPrintA4, 80);
            }}
            </script>
        </body>
        </html>
        """,
        height=44,
    )


@st.cache_data(show_spinner=False)
def _command_bar_css() -> str:
    return """
        <style>
        @media screen {
        .bayyinah-cmd-bar {
            background: #ffffff;
            border: 1px solid #dbe3ee;
            border-radius: 13px;
            padding: 8px 16px;
            margin-bottom: 8px;
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
            direction: rtl;
            box-shadow: none;
            overflow: visible;
        }
        .bayyinah-cmd-title {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: 10px;
            min-width: 0;
            max-width: 100%;
        }
        .bayyinah-cmd-title span {
            white-space: normal;
            overflow: visible;
        }
        .bayyinah-status-pill {
            font-size: 11.5px;
            font-weight: 700;
            color: #0f4c81;
            background: #e8eef6;
            border: 1px solid #dbe3ee;
            padding: 2px 9px;
            border-radius: 999px;
            white-space: normal;
            max-width: 100%;
        }
        }
</style>
        """

def render_compact_command_header(on_save_callback=None, on_reset_callback=None, report_html: str = "", auto_print: bool = False):
    """شريط علوي زجاجي رفيع يوفر ثلث مساحة الشاشة ويضع الحفظ والطباعة الفورية أمام العين."""
    st.markdown(_command_bar_css(), unsafe_allow_html=True)
    col_brand, col_save, col_print, col_new = st.columns([3.4, 1, 1.15, 1])
    with col_brand:
        acc_no = str(_read_core_accident_value("p1_acc_number") or "").strip()
        acc_badge = f"رقم الحادث: {acc_no}" if acc_no else "معاملة قيد الإعداد"
        saved_at = html.escape(str(st.session_state.get("last_saved_time") or "لم يتم الحفظ بعد"))
        st.markdown(
            f"""
            <div class="bayyinah-cmd-bar">
                <div class="bayyinah-cmd-title">
                    <span style="font-size:20px; font-weight:900; color:#0f172a; letter-spacing:0.4px;">🛡️ منظومة بَيِّنَة</span>
                    <span style="font-size:12.5px; color:#0f4c81; font-weight:600;">المنصة الذكية لتقارير الحوادث المرورية</span>
                </div>
                <span class="bayyinah-status-pill">● {html.escape(acc_badge)} · آخر حفظ: {saved_at}</span>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with col_save:
        if st.button("💾 حفظ واعتماد البيانات", key="_top_cmd_save", use_container_width=True):
            if callable(on_save_callback):
                on_save_callback()
            else:
                perform_manual_save(show_toast=True)
    with col_print:
        if report_html:
            render_direct_print_button(
                report_html,
                label="🖨️ طباعة فورية A4",
                btn_id="top",
                auto_print=auto_print,
            )
        elif st.button("🖨️ طباعة فورية A4", key="_top_cmd_print_build", use_container_width=True):
            st.session_state["_araq_build_print_html"] = True
            st.rerun()
    with col_new:
        if st.button("حادث جديد", key="_top_cmd_reset", width="stretch"):
            st.session_state["_confirm_new_accident"] = True
            st.rerun()
        if render_action_confirm(
            "_confirm_new_accident",
            "سيُمسح ملف الحادث الحالي غير المحفوظ. هل تريد بدء حادث جديد؟",
            "تأكيد حادث جديد",
            "_top_cmd_reset_yes",
            "_top_cmd_reset_no",
        ):
            _clear_bayyinah_saved_state()
            if callable(on_reset_callback):
                on_reset_callback()
                st.rerun()

def inject_tab_completion_badges(tab_done_flags: list):
    """إضافة علامة ✓ خضراء للتبويبات المكتملة مع الحفاظ الكامل على استقرار التبويب المفتوح."""
    flags_json = json.dumps([bool(item) for item in tab_done_flags])
    components.html(
        f"""
        <script>
        (function() {{
            const flags = {flags_json};
            const parentDoc = window.parent && window.parent.document;
            if (!parentDoc) return;
            if (window.frameElement) {{
                const wrap = window.frameElement.closest('[data-testid="stElementContainer"], .element-container');
                if (wrap) wrap.style.cssText = "height:0!important;min-height:0!important;margin:0!important;padding:0!important;overflow:hidden!important;";
            }}
            const tabs = parentDoc.querySelectorAll('[data-baseweb="tab"]');
            tabs.forEach((tabEl, idx) => {{
                const oldBadge = tabEl.querySelector('.bayyinah-tab-check');
                if (oldBadge) oldBadge.remove();
                if (flags[idx]) {{
                    const badge = parentDoc.createElement('span');
                    badge.className = 'bayyinah-tab-check';
                    badge.textContent = ' ✓';
                    badge.style.cssText = 'color:#34d399;font-weight:900;margin-right:5px;font-size:14px;';
                    tabEl.appendChild(badge);
                }}
            }});
        }})();
        </script>
        """,
        height=0,
        width=0,
    )

def _report_tab_done_flags():
    def _filled(key):
        return bool(str(st.session_state.get(key) or "").strip())
    party_rows = st.session_state.get("parties") or []
    has_party_name = any(
        isinstance(row, dict) and str(row.get("الاسم") or "").strip()
        for row in party_rows
    )
    done_tab1 = (
        bool(str(_read_core_accident_value("p1_acc_number") or "").strip())
        or _filled("hijri_date")
        or bool(str(_read_core_accident_value("p1_acc_location") or "").strip())
        or has_party_name
    )
    done_analysis = _filled("accident_results") or _filled("technical_description") or bool(st.session_state.get("selected_articles"))
    done_actions = _filled(SAVED_PROCEDURES_TEXT) or _filled("actions_taken_editor")
    done_sketch = str(st.session_state.get("sketch_data_url") or "").startswith("data:image/")
    done_print = bool(st.session_state.get("gallery_photos"))
    done_analysis_actions = done_analysis or done_actions
    return [done_tab1, done_sketch, done_analysis_actions, done_print]

def _sync_sketch_legend_from_asphalt_items(state, key_prefix: str = "legend_key_") -> None:
    """أضف مدلولات الحشائش / أثر الفرامل المستقل / أثر الدماء تلقائياً عند استخدامها في الكروكي."""
    if not isinstance(state, dict):
        return
    items = state.get("items") if isinstance(state.get("items"), list) else []
    type_labels = {
        "grass": "🌿 حشائش / أعشاب جانبية",
        "free_skid": "🛞 أثر فرامل مستقل",
        "blood": "🩸 أثر دماء",
    }
    present = []
    seen = set()
    for it in items:
        if not isinstance(it, dict):
            continue
        t = str(it.get("type") or "").strip()
        if t in type_labels and t not in seen:
            seen.add(t)
            present.append(type_labels[t])
    if not present:
        return
    existing = [str(st.session_state.get(f"{key_prefix}{i}") or "").strip() for i in range(1, 11)]
    for label in present:
        if any(label in txt or label.replace("🌿 ", "").replace("🛞 ", "").replace("🩸 ", "") in txt for txt in existing):
            continue
        placed = False
        for i in range(5, 11):
            key = f"{key_prefix}{i}"
            if not str(st.session_state.get(key) or "").strip():
                st.session_state[key] = f"{i} - {label}"
                existing[i - 1] = st.session_state[key]
                placed = True
                break
        if placed:
            continue
        for i in range(1, 11):
            key = f"{key_prefix}{i}"
            if not str(st.session_state.get(key) or "").strip():
                st.session_state[key] = f"{i} - {label}"
                break


def render_compact_sketch_legends(key_prefix: str = "sketch_legend_"):
    """عرض أول 4 مدلولات في عمودين متجاورين وطي المدلولات 5-10 لترتيب صفحة التخطيط."""
    st.markdown(
        "<div style='font-size:14.5px; font-weight:800; color:#e0f2fe; margin:8px 0 6px 0; text-align:right;'>📌 مدلولات ومفاتيح الرسم الكروكي</div>",
        unsafe_allow_html=True,
    )
    defaults = {
        1: "المركبة الأولى (الطرف الأول)",
        2: "المركبة الثانية (الطرف الثاني)",
        3: "نقطة الاصطدام والالتقاء (X)",
        4: "اتجاه سير المركبات قبل الحادث",
    }
    r1_c1, r1_c2 = st.columns(2)
    for idx, col in [(1, r1_c1), (2, r1_c2)]:
        key_name = f"{key_prefix}{idx}"
        st.session_state.setdefault(key_name, defaults.get(idx, ""))
        with col:
            st.text_input(f"مدلول رقم ({idx})", key=key_name)
    r2_c1, r2_c2 = st.columns(2)
    for idx, col in [(3, r2_c1), (4, r2_c2)]:
        key_name = f"{key_prefix}{idx}"
        st.session_state.setdefault(key_name, defaults.get(idx, ""))
        with col:
            st.text_input(f"مدلول رقم ({idx})", key=key_name)
    has_extra = any(str(st.session_state.get(f"{key_prefix}{i}", "")).strip() for i in range(5, 11))
    with st.expander("➕ إضافة مدلولات تفصيلية إضافية (من 5 إلى 10)", expanded=has_extra):
        for start_i in range(5, 11, 2):
            ec1, ec2 = st.columns(2)
            with ec1:
                st.text_input(f"مدلول رقم ({start_i})", key=f"{key_prefix}{start_i}")
            with ec2:
                st.text_input(f"مدلول رقم ({start_i + 1})", key=f"{key_prefix}{start_i + 1}")

OFFICIAL_A4_HIGH_CONTRAST_CSS = """
/* OFFICIAL_A4_HIGH_CONTRAST_CSS: سواد رسمي صريح وحدود حادة للمعاينة والطباعة */
.a4-sheet, .page, .report-page {
    color: #000000 !important;
    background: #ffffff !important;
    -webkit-print-color-adjust: exact !important;
    print-color-adjust: exact !important;
}
.a4-sheet table:not(.sign-table), .page table:not(.sign-table), .report-page table:not(.sign-table) {
    border-collapse: collapse !important;
    border: 1.5px solid #000000 !important;
    width: 100% !important;
}
.a4-sheet table:not(.sign-table) th, .page table:not(.sign-table) th, .report-page table:not(.sign-table) th {
    background-color: #dcefe4 !important;
    color: #000000 !important;
    font-weight: 800 !important;
    border: 1.1px solid #000000 !important;
    padding: 4px 6px !important;
}
.a4-sheet table:not(.sign-table) td, .page table:not(.sign-table) td, .report-page table:not(.sign-table) td {
    color: #000000 !important;
    font-weight: 600 !important;
    border: 1px solid #000000 !important;
    padding: 4px 6px !important;
}
.a4-sheet .section-title, .page .section-title, .report-page .section-title, .page .box-header {
    background-color: #dcefe4 !important;
    color: #000000 !important;
    font-weight: 800 !important;
    border: 1.3px solid #000000 !important;
}
.a4-sheet p, .page p, .a4-sheet span, .page span, .page div:not(.official-footer-col-center) {
    color: #000000;
}
.official-footer-line-primary,
.official-footer-line-secondary {
    border-top-color: #1b4332 !important;
}
.footer-col-center {
    color: #1b4332 !important;
}
.footer-page-num {
    display: none !important;
}
"""

def _quick_save_from_header():
    perform_manual_save(show_toast=True)

VIDEO_MARKER_START = "[بداية القرائن المرئية]"
VIDEO_MARKER_END = "[نهاية القرائن المرئية]"
VIDEO_SOURCE_OPTIONS = [
    "كاميرا مراقبة أمنية (CCTV)",
    "كاميرا مركبة (داش كام - Dashcam)",
    "كاميرا منشأة تجارية / خاصة محيطة",
    "كاميرات الرصد الآلي / المدن الذكية",
    "تصوير هاتف محمول موثق",
]
VIDEO_CLARITY_OPTIONS = [
    "واضح وموثق بختم زمني (تاريخ ووقت)",
    "واضح الدقة (بدون ختم زمني ظاهر)",
    "متوسط الوضوح ولكن يُظهر آلية الاصطدام",
    "زاوية بعيدة تُظهر اتجاهات المركبات فقط",
]
VIDEO_FINDING_OPTIONS = [
    "رصد لحظة الاصطدام وزاوية الدخول بدقة",
    "ثبوت انحراف المركبة المتسببة بشكل مفاجئ على مسار الطرف الآخر",
    "تجاوز السرعة النظامية وعدم ظهور إضاءة المكابح قبل الاصطدام",
    "ثبوت قطع الإشارة الضوئية الحمراء بالصوت والصورة",
    "ثبوت السير عكس اتجاه الحركة المرورية",
    "رصد قرائن تدل على تعمد الصدم أو المطاردة والمضايقة (شبهة جنائية)",
    "رصد هروب المركبة المتسببة من مسرح الحادث عقب الاصطدام مباشرة",
    "ثبوت هوية السائق الفعلي وقت الاصطدام قبل محاولة الاستبدال",
    "تأكيد التوقف النظامي للمركبة المتضررة قبل تعرضها للصدم",
]
CRIMINAL_SUSPICION_MARKERS = ("تعمد", "مطاردة", "مضايقة")
CRIMINAL_SUSPICION_SENTENCE = (
    "وحيث إن المعطيات والقرائن المرئية رصدت شبهة تعمد أو مطاردة، فإن الواقعة تنتفي عنها الصفة المرورية البحتة، "
    "وتستوجب إحالة الأوراق والطرفين إلى مركز الشرطة المختص لاستكمال إجراءات الاستدلال الجنائي وتطبيق المقتضى النظامي."
)
VIDEO_CLIP_MIN = 1
VIDEO_CLIP_MAX = 10
VIDEO_HAS_OPTIONS = ["لا فيديو", "يوجد توثيق"]
VISION_MODEL_NAMES = (
    "meta-llama/llama-4-scout-17b-16e-instruct",
    "meta-llama/llama-4-maverick-17b-128e-instruct",
)
TEXT_MODEL_NAMES = (
    "llama-3.3-70b-versatile",
    "meta-llama/llama-4-scout",
    "llama-3.1-8b-instant",
    "qwen-qwq-32b",
)
HOW_SECTION = "===كيفية وقوع الحادث==="
RESULTS_SECTION = "===نتائج الحادث==="

def _blank_video_clip():
    return {
        "source": VIDEO_SOURCE_OPTIONS[0],
        "clarity": VIDEO_CLARITY_OPTIONS[0],
        "timestamp": "",
        "findings": [],
        "notes": "",
    }

def _normalize_video_clip(raw):
    clip = _blank_video_clip()
    if isinstance(raw, dict):
        if raw.get("source") in VIDEO_SOURCE_OPTIONS:
            clip["source"] = raw["source"]
        if raw.get("clarity") in VIDEO_CLARITY_OPTIONS:
            clip["clarity"] = raw["clarity"]
        clip["timestamp"] = str(raw.get("timestamp") or "").strip()
        findings = raw.get("findings") if isinstance(raw.get("findings"), list) else []
        clip["findings"] = [item for item in findings if item in VIDEO_FINDING_OPTIONS]
        clip["notes"] = str(raw.get("notes") or "").strip()
    return clip

def _clamp_clip_count(value):
    try:
        count = int(value)
    except (TypeError, ValueError):
        count = VIDEO_CLIP_MIN
    return max(VIDEO_CLIP_MIN, min(VIDEO_CLIP_MAX, count))

def _normalize_loaded_video_state():
    raw_has = str(st.session_state.get("has_video") or "")
    if raw_has in ("لا يوجد مقطع فيديو", "لا فيديو"):
        st.session_state.has_video = "لا فيديو"
    elif "توثيق" in raw_has or raw_has.startswith("نعم"):
        st.session_state.has_video = "يوجد توثيق"
    else:
        st.session_state.has_video = "لا فيديو"
    clips = st.session_state.get("video_clips")
    if not isinstance(clips, list) or not clips:
        legacy = _blank_video_clip()
        if st.session_state.get("video_source") in VIDEO_SOURCE_OPTIONS:
            legacy["source"] = st.session_state.video_source
        if st.session_state.get("video_clarity") in VIDEO_CLARITY_OPTIONS:
            legacy["clarity"] = st.session_state.video_clarity
        legacy["timestamp"] = str(st.session_state.get("video_timestamp") or "").strip()
        old_findings = st.session_state.get("video_findings")
        if isinstance(old_findings, list):
            legacy["findings"] = [item for item in old_findings if item in VIDEO_FINDING_OPTIONS]
        legacy["notes"] = str(st.session_state.get("video_custom_notes") or "").strip()
        clips = [legacy]
    clips = [_normalize_video_clip(item) for item in clips][:VIDEO_CLIP_MAX]
    if not clips:
        clips = [_blank_video_clip()]
    count = _clamp_clip_count(st.session_state.get("video_clip_count", len(clips)))
    while len(clips) < count:
        clips.append(_blank_video_clip())
    st.session_state.video_clips = clips[:count]
    st.session_state.video_clip_count = count

def _sync_video_clips(count):
    count = _clamp_clip_count(count)
    clips = [_normalize_video_clip(item) for item in (st.session_state.get("video_clips") or [])]
    while len(clips) < count:
        clips.append(_blank_video_clip())
    st.session_state.video_clips = clips[:count]
    return st.session_state.video_clips

def _store_clip_fields():
    count = _clamp_clip_count(st.session_state.get("video_clip_count"))
    clips = []
    for index in range(count):
        findings = st.session_state.get(f"clip_{index}_findings", [])
        if not isinstance(findings, list):
            findings = []
        clips.append(_normalize_video_clip({
            "source": st.session_state.get(f"clip_{index}_source"),
            "clarity": st.session_state.get(f"clip_{index}_clarity"),
            "timestamp": st.session_state.get(f"clip_{index}_timestamp", ""),
            "findings": findings,
            "notes": st.session_state.get(f"clip_{index}_notes", ""),
        }))
    st.session_state.video_clips = clips

def _active_video_clips():
    count = _clamp_clip_count(st.session_state.get("video_clip_count"))
    stored = _sync_video_clips(count)
    clips = []
    for index, clip in enumerate(stored):
        findings = st.session_state.get(f"clip_{index}_findings", clip["findings"])
        if not isinstance(findings, list):
            findings = []
        clips.append(_normalize_video_clip({
            "source": st.session_state.get(f"clip_{index}_source", clip["source"]),
            "clarity": st.session_state.get(f"clip_{index}_clarity", clip["clarity"]),
            "timestamp": st.session_state.get(f"clip_{index}_timestamp", clip["timestamp"]),
            "findings": findings,
            "notes": st.session_state.get(f"clip_{index}_notes", clip["notes"]),
        }))
    return clips

def _extract_marked_block(text):
    text = str(text or "")
    if VIDEO_MARKER_START in text and VIDEO_MARKER_END in text:
        return text.split(VIDEO_MARKER_START, 1)[1].split(VIDEO_MARKER_END, 1)[0].strip()
    return ""

def _strip_marked_block(text):
    text = str(text or "")
    if VIDEO_MARKER_START in text and VIDEO_MARKER_END in text:
        pre, rest = text.split(VIDEO_MARKER_START, 1)
        _, post = rest.split(VIDEO_MARKER_END, 1)
        return f"{pre.rstrip()}\n\n{post.lstrip()}".strip()
    return text.strip()

def _upsert_marked_block(text, block):
    base = _strip_marked_block(text)
    block = str(block or "").strip()
    if not block:
        return base
    marked = f"{VIDEO_MARKER_START}\n{block}\n{VIDEO_MARKER_END}"
    return f"{base}\n\n{marked}".strip() if base else marked

def _clip_shows_criminal_suspicion(clip):
    observations = " ".join(clip.get("findings") or [])
    observations = f"{observations} {clip.get('notes') or ''}"
    return any(marker in observations for marker in CRIMINAL_SUSPICION_MARKERS)

def _manual_evidence_blocks():
    clips = _active_video_clips()
    how_lines = []
    result_lines = []
    legal_lines = []
    for index, clip in enumerate(clips, start=1):
        findings = "، ".join(clip["findings"]) if clip["findings"] else "رصد آلية وحركة المركبات لحظة وقوع الحادث"
        time_clause = f" والموثق زمنياً عند ({clip['timestamp']})" if clip["timestamp"] else ""
        notes = f"؛ كما أظهر التسجيل أن ({clip['notes']})" if clip["notes"] else ""
        how_lines.append(
            f"المقطع ({index}): تعززت المعاينة الفنية بالاطلاع على التسجيل المرئي المستخرج من ({clip['source']}) "
            f"وهو ({clip['clarity']}){time_clause}، حيث أظهر المقطع: {findings}{notes}."
        )
        result_lines.append(f"{index}- ثبت من المقطع المرئي ({clip['source']}): {findings}.")
        legal_line = (
            f"المقطع ({index}): حُجية القرينة المرئية من ({clip['source']}) ({clip['clarity']}){time_clause}، "
            f"والمشاهدات المدونة: {findings}{notes}."
        )
        if _clip_shows_criminal_suspicion(clip):
            legal_line = f"{legal_line} {CRIMINAL_SUSPICION_SENTENCE}"
        legal_lines.append(legal_line)
    return "\n".join(how_lines), "\n".join(result_lines), "\n".join(legal_lines)

def _apply_marked_analysis(parsed):
    how_text = str((parsed or {}).get("technical_description") or "").strip()
    results_text = str((parsed or {}).get("accident_results") or "").strip()
    legal_text = str((parsed or {}).get("legal_opinion") or "").strip()
    if not how_text and not results_text and not legal_text:
        return False
    _ensure_tab3_locked_text_defaults()
    if how_text and not _tab3_text_is_manual("technical_description"):
        merged = _upsert_marked_block(_read_tab3_saved_text("technical_description"), how_text)
        _write_tab3_saved_text("technical_description", merged, mark_manual=False)
        _bump_tab3_text_rev("technical_description")
    if results_text and not _tab3_text_is_manual("accident_results"):
        merged = _upsert_marked_block(_read_tab3_saved_text("accident_results"), results_text)
        _write_tab3_saved_text("accident_results", merged, mark_manual=False)
        _bump_tab3_text_rev("accident_results")
    if legal_text and not _tab3_text_is_manual("p1_reasons"):
        merged = _upsert_marked_block(_read_tab3_saved_text("p1_reasons"), legal_text)
        _write_tab3_saved_text("p1_reasons", merged, mark_manual=False)
        _bump_tab3_text_rev("p1_reasons")
    st.session_state.video_injected_text = how_text or results_text or legal_text
    return True

def insert_manual_video_evidence():
    how_block, results_block, legal_block = _manual_evidence_blocks()
    _apply_marked_analysis({
        "technical_description": how_block,
        "accident_results": results_block,
        "legal_opinion": legal_block,
    })

def remove_manual_video_evidence():
    _ensure_tab3_locked_text_defaults()
    _write_tab3_saved_text(
        "technical_description",
        _strip_marked_block(_read_tab3_saved_text("technical_description")),
        mark_manual=None,
    )
    _write_tab3_saved_text(
        "accident_results",
        _strip_marked_block(_read_tab3_saved_text("accident_results")),
        mark_manual=None,
    )
    _write_tab3_saved_text(
        "p1_reasons",
        _strip_marked_block(_read_tab3_saved_text("p1_reasons")),
        mark_manual=None,
    )
    _bump_tab3_text_rev("technical_description")
    _bump_tab3_text_rev("accident_results")
    _bump_tab3_text_rev("p1_reasons")
    st.session_state.video_injected_text = ""

def _local_secrets_file():
    return Path(__file__).resolve().parent / ".streamlit" / "secrets.toml"

def _groq_key_from_local_file():
    path = _local_secrets_file()
    if not path.is_file():
        return ""
    try:
        import tomllib
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except Exception:
        return ""
    if not isinstance(data, dict) or "GROQ_API_KEY" not in data:
        return ""
    return str(data.get("GROQ_API_KEY") or "").strip()

def _groq_secret_key():
    try:
        if "GROQ_API_KEY" in st.secrets:
            return str(st.secrets["GROQ_API_KEY"] or "").strip()
    except Exception:
        pass
    return _groq_key_from_local_file()

def get_active_analysis_key():
    typed = str(st.session_state.get("api_key_persist") or "").strip()
    if typed:
        return typed
    return _groq_secret_key()

def _analysis_base_url(api_key):
    if api_key.startswith("xai-"):
        return "https://api.x.ai/v1"
    if api_key.startswith("sk-") and not api_key.startswith("gsk_"):
        return "https://api.openai.com/v1"
    return "https://api.groq.com/openai/v1"

def _sections_from_model_text(text):
    raw = str(text or "")
    if HOW_SECTION not in raw or RESULTS_SECTION not in raw:
        return "", ""
    how_text = raw.split(HOW_SECTION, 1)[1].split(RESULTS_SECTION, 1)[0].strip()
    results_text = raw.split(RESULTS_SECTION, 1)[1].strip()
    return how_text, results_text

def _optional_cv2():
    try:
        import cv2
    except Exception:
        return None
    return cv2

def _redact_secret(message, *secrets):
    text = str(message or "")
    for secret in secrets:
        if secret:
            text = text.replace(secret, "•••")
    return text

def _upload_token(uploaded):
    if uploaded is None:
        return ""
    file_id = str(getattr(uploaded, "file_id", "") or "")
    name = str(getattr(uploaded, "name", "") or "")
    size = getattr(uploaded, "size", None)
    if size is None:
        try:
            size = len(uploaded.getvalue())
        except Exception:
            size = 0
    return f"{file_id}:{name}:{size}"

def _bulk_uploads():
    bulk = st.session_state.get("video_bulk_files") or []
    if bulk is None:
        return []
    if isinstance(bulk, list):
        return [item for item in bulk if item is not None]
    return [bulk]

def _effective_clip_file(index, bulk):
    per_clip = st.session_state.get(f"clip_file_{index}")
    if per_clip is not None:
        return per_clip
    if index < len(bulk):
        return bulk[index]
    return None

def _clip_prompt_line(index, clip):
    findings = "، ".join(clip["findings"]) if clip["findings"] else "لا توجد مشاهدات مدونة"
    return (
        f"المقطع {index + 1}: المصدر {clip['source']}، الوضوح {clip['clarity']}، "
        f"وقت اللقطة {clip['timestamp'] or 'غير محدد'}، المشاهدات المدونة: {findings}، "
        f"ملاحظات الباحث: {clip['notes'] or 'لا يوجد'}."
    )

def _analysis_prompt(clips, watched):
    if watched:
        intro = [
            "أنت خبير معاينة حوادث مرورية. اعتمد على اللقطات المرفقة والبيانات المكتوبة فقط.",
            "لا تخترع وقائع غير ظاهرة في اللقطات أو غير مكتوبة أدناه.",
        ]
    else:
        intro = [
            "لم تُرسل إليك لقطات، ولا تملك مشاهدة للمقطع.",
            "لا تخترع حركة مركبات أو ألواناً أو وقائع مرئية لم تُذكر كتابةً أدناه.",
            "إن نقصت البيانات المكتوبة فقل صراحة إن التفاصيل المرئية غير متاحة لأن التحليل نصي بلا مشاهدة.",
        ]
    return "\n".join(intro + [
        "أجب بهذا الشكل الحرفي دون مقدمات:",
        HOW_SECTION,
        "فقرة كيفية وقوع الحادث",
        RESULTS_SECTION,
        "نتائج الحادث نقاطاً مرقمة",
        "لا تذكر مفاتيح API.",
        "البيانات المكتوبة:",
        *[_clip_prompt_line(index, clip) for index, clip in enumerate(clips)],
    ])

def _extract_clip_frames(uploads):
    cv2 = _optional_cv2()
    if cv2 is None:
        return []
    frames = []
    for _index, _clip, uploaded in uploads:
        suffix = Path(getattr(uploaded, "name", "") or "").suffix.lower()
        if suffix not in {".mp4", ".mov", ".avi", ".mkv"}:
            suffix = ".mp4"
        temp_path = ""
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as handle:
                handle.write(uploaded.getvalue())
                temp_path = handle.name
            capture = cv2.VideoCapture(temp_path)
            total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            if total > 1:
                positions = [max(0, int(total * 0.35)), max(0, int(total * 0.7))]
            else:
                positions = [0]
            taken = 0
            for position in positions:
                if taken >= 2:
                    break
                capture.set(cv2.CAP_PROP_POS_FRAMES, position)
                ok, frame = capture.read()
                if not ok or frame is None:
                    continue
                height, width = frame.shape[:2]
                if width != 720 and width > 0:
                    scaled_height = max(1, int(height * (720 / width)))
                    frame = cv2.resize(frame, (720, scaled_height))
                encoded, buffer = cv2.imencode(
                    ".jpg",
                    frame,
                    [int(cv2.IMWRITE_JPEG_QUALITY), 75],
                )
                if encoded:
                    frames.append(base64.b64encode(buffer.tobytes()).decode("ascii"))
                    taken += 1
            capture.release()
        except Exception:
            continue
        finally:
            if temp_path:
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
    return frames

def _chat_completion(base_url, api_key, model_name, content):
    import requests
    response = requests.post(
        f"{base_url}/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model_name,
            "temperature": 0.1,
            "messages": [{"role": "user", "content": content}],
        },
        timeout=90,
    )
    response.raise_for_status()
    payload = response.json()
    return payload["choices"][0]["message"]["content"]

def _available_model_names(base_url, api_key):
    import requests
    try:
        response = requests.get(
            f"{base_url}/models",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception:
        return []
    names = []
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return []
    for item in data:
        model_id = str(item.get("id") or "").strip() if isinstance(item, dict) else ""
        lowered = model_id.lower()
        if not model_id or any(word in lowered for word in ("whisper", "guard", "tts")):
            continue
        names.append(model_id)
    return names

def _message_content(prompt, frames):
    if not frames:
        return prompt
    content = [{"type": "text", "text": prompt}]
    for encoded in frames:
        content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{encoded}"},
        })
    return content

def _apply_section_analysis(how_text, results_text):
    if not how_text and not results_text:
        return False
    _ensure_tab3_locked_text_defaults()
    if how_text and not _tab3_text_is_manual("technical_description"):
        merged = _upsert_marked_block(_read_tab3_saved_text("technical_description"), how_text)
        _write_tab3_saved_text("technical_description", merged, mark_manual=False)
        _bump_tab3_text_rev("technical_description")
    if results_text and not _tab3_text_is_manual("accident_results"):
        merged = _upsert_marked_block(_read_tab3_saved_text("accident_results"), results_text)
        _write_tab3_saved_text("accident_results", merged, mark_manual=False)
        _bump_tab3_text_rev("accident_results")
    st.session_state.video_injected_text = how_text or results_text
    return True

def analyze_video_evidence():
    api_key = get_active_analysis_key()
    clips = _active_video_clips()
    bulk = _bulk_uploads()
    uploads = []
    for index, clip in enumerate(clips):
        media = _effective_clip_file(index, bulk)
        if media is not None:
            uploads.append((index, clip, media))
    has_notes = any(clip["notes"] or clip["findings"] for clip in clips)
    if not uploads and not has_notes:
        st.warning("أرفق مقطعاً أو دوّن مشاهدات الباحث قبل التحليل.")
        return False
    if not api_key:
        st.error("لا يوجد مفتاح تحليل في حقل القائمة أو في الأسرار.")
        return False
    frames = _extract_clip_frames(uploads) if uploads else []
    base_url = _analysis_base_url(api_key)
    text_models = list(TEXT_MODEL_NAMES)
    for model_name in _available_model_names(base_url, api_key):
        if model_name not in text_models:
            text_models.append(model_name)
    attempts = []
    if frames:
        attempts.extend((model_name, True) for model_name in VISION_MODEL_NAMES)
    attempts.extend((model_name, False) for model_name in text_models)
    last_error = None
    for model_name, use_frames in attempts:
        try:
            content = _message_content(
                _analysis_prompt(clips, watched=bool(use_frames and frames)),
                frames if use_frames else [],
            )
            raw = _chat_completion(base_url, api_key, model_name, content)
            how_text, results_text = _sections_from_model_text(raw)
            if not _apply_section_analysis(how_text, results_text):
                last_error = RuntimeError(f"{model_name} بلا قسمين قابلين للإدراج")
                continue
            st.session_state.video_analysis_backend = "vision" if use_frames else "text"
            st.toast("تم إدراج ناتج التحليل في حقلي الكيفية والنتائج", icon="🎥")
            return True
        except Exception as error:
            last_error = error
    st.error(f"تعذر التحليل: {_redact_secret(last_error, api_key)}")
    return False

def render_video_evidence_engine():
    with st.container(key="video-evidence"):
        st.subheader("🎥 محرك القرائن الرقمية والتوثيق المرئي")
        if st.session_state.get("has_video") not in VIDEO_HAS_OPTIONS:
            st.session_state.has_video = "لا فيديو"
        has_video = st.radio(
            "هل يتوفر توثيق مرئي للحادث؟",
            options=VIDEO_HAS_OPTIONS,
            key="has_video",
            horizontal=True
        )
        if has_video == "لا فيديو":
            st.info("ℹ️ لا يوجد تسجيل مرئي مرفق؛ يعتمد التقرير الفني والمسؤولية النظامية على الآثار المادية، والمعاينة الميدانية، وأقوال الأطراف.")
            return
        st.file_uploader(
            "رفع جماعي لعدة مقاطع (mp4/mov/avi/mkv)",
            type=["mp4", "mov", "avi", "mkv"],
            accept_multiple_files=True,
            key="video_bulk_files",
        )
        current = _clamp_clip_count(st.session_state.get("video_clip_count"))
        bulk_now = _bulk_uploads()
        bulk_signature = "|".join(_upload_token(item) for item in bulk_now)
        if bulk_now and bulk_signature != st.session_state.get("video_bulk_signature"):
            st.session_state.video_bulk_signature = bulk_signature
            grown = min(VIDEO_CLIP_MAX, max(current, len(bulk_now)))
            if grown != current:
                st.session_state.video_clip_count = grown
                _sync_video_clips(grown)
                current = grown
        add_col, remove_col = st.columns(2)
        with add_col:
            if st.button("➕ إضافة مقطع", width="stretch"):
                st.session_state.video_clip_count = min(VIDEO_CLIP_MAX, current + 1)
                _sync_video_clips(st.session_state.video_clip_count)
                st.rerun()
        with remove_col:
            if st.button("➖ إنقاص مقطع", width="stretch", disabled=current <= VIDEO_CLIP_MIN):
                st.session_state.video_clip_count = max(VIDEO_CLIP_MIN, current - 1)
                _sync_video_clips(st.session_state.video_clip_count)
                for index in range(st.session_state.video_clip_count, VIDEO_CLIP_MAX):
                    for suffix in ("source", "clarity", "timestamp", "findings", "notes"):
                        st.session_state.pop(f"clip_{index}_{suffix}", None)
                    st.session_state.pop(f"clip_file_{index}", None)
                st.rerun()
        count = st.number_input(
            "عدد المقاطع",
            min_value=VIDEO_CLIP_MIN,
            max_value=VIDEO_CLIP_MAX,
            step=1,
            key="video_clip_count",
            on_change=_store_clip_fields,
        )
        clips = _sync_video_clips(int(count))
        for index, clip in enumerate(clips):
            st.session_state.setdefault(f"clip_{index}_source", clip["source"])
            st.session_state.setdefault(f"clip_{index}_clarity", clip["clarity"])
            st.session_state.setdefault(f"clip_{index}_timestamp", clip["timestamp"])
            st.session_state.setdefault(f"clip_{index}_findings", list(clip["findings"]))
            st.session_state.setdefault(f"clip_{index}_notes", clip["notes"])
            if st.session_state.get(f"clip_{index}_source") not in VIDEO_SOURCE_OPTIONS:
                st.session_state[f"clip_{index}_source"] = VIDEO_SOURCE_OPTIONS[0]
            if st.session_state.get(f"clip_{index}_clarity") not in VIDEO_CLARITY_OPTIONS:
                st.session_state[f"clip_{index}_clarity"] = VIDEO_CLARITY_OPTIONS[0]
            stored_findings = st.session_state.get(f"clip_{index}_findings")
            if not isinstance(stored_findings, list):
                stored_findings = []
            st.session_state[f"clip_{index}_findings"] = [
                item for item in stored_findings if item in VIDEO_FINDING_OPTIONS
            ]
        clip_tabs = st.tabs([f"المقطع {index + 1}" for index in range(len(clips))])
        for index, tab in enumerate(clip_tabs):
            with tab:
                col_v1, col_v2, col_v3 = st.columns(3)
                with col_v1:
                    st.selectbox(
                        "مصدر المقطع",
                        options=VIDEO_SOURCE_OPTIONS,
                        key=f"clip_{index}_source",
                        on_change=_store_clip_fields,
                    )
                with col_v2:
                    st.selectbox(
                        "درجة الوضوح",
                        options=VIDEO_CLARITY_OPTIONS,
                        key=f"clip_{index}_clarity",
                        on_change=_store_clip_fields,
                    )
                with col_v3:
                    st.text_input(
                        "وقت اللقطة",
                        placeholder="اختياري: 00:45 / الساعة 10:15 م",
                        key=f"clip_{index}_timestamp",
                        on_change=_store_clip_fields,
                    )
                st.multiselect(
                    "مشاهدات فنية",
                    options=VIDEO_FINDING_OPTIONS,
                    key=f"clip_{index}_findings",
                    on_change=_store_clip_fields,
                )
                st.text_area(
                    "تفاصيل الباحث",
                    placeholder="لون المركبة، حركة المشاة، حالة الطريق أثناء التصوير...",
                    key=f"clip_{index}_notes",
                    height=80,
                    on_change=_store_clip_fields,
                )
                uploaded_video = st.file_uploader(
                    "رفع اختياري لهذا المقطع (mp4/mov/avi/mkv)",
                    type=["mp4", "mov", "avi", "mkv"],
                    key=f"clip_file_{index}",
                )
                preview = uploaded_video if uploaded_video is not None else (
                    bulk_now[index] if index < len(bulk_now) else None
                )
                if preview is not None:
                    origin = "المقطع الخاص" if uploaded_video is not None else "الرفع الجماعي"
                    with st.expander(f"▶️ معاينة المقطع ({origin})", expanded=False):
                        st.video(preview)
        btn_insert, btn_remove = st.columns(2)
        with btn_insert:
            if st.button("إدراج وتحديث فقرة القرائن", width="stretch"):
                insert_manual_video_evidence()
                st.toast("تم تحديث القرائن في الكيفية والنتائج والرأي بين علامتي البداية والنهاية", icon="🎥")
        with btn_remove:
            if st.button("إزالة فقرات القرائن", width="stretch"):
                remove_manual_video_evidence()
                st.session_state.video_analysis_backend = ""
                st.toast("تمت إزالة فقرات القرائن المرئية من الحقول الثلاثة", icon="ℹ️")

def _accident_form_completely_empty() -> bool:
    number = str(st.session_state.get("p1_acc_number") or st.session_state.get(SAVED_ACC_NUMBER) or "").strip()
    location = str(st.session_state.get("p1_acc_location") or st.session_state.get(SAVED_ACC_LOCATION) or "").strip()
    cause = str(st.session_state.get("p1_acc_cause") or st.session_state.get(SAVED_ACC_CAUSE) or "").strip()
    how = str(st.session_state.get("saved_technical_description_text") or st.session_state.get("technical_description") or "").strip()
    parties = st.session_state.get("parties") or st.session_state.get("p1_parties_records") or []
    names = [str(row.get("الاسم") or "").strip() for row in parties if isinstance(row, dict)]
    return not number and not location and not cause and not how and not any(names)


def _seed_araq_accident_memory() -> None:
    """يملأ حادث طريق عرق في الذاكرة فقط، دون لمس active_tab ودون rerun ودون كتابة قرص."""
    hijri = "1448/06/20"
    acc_time = "08:00 م"
    cause = "عدم إعطاء الأفضلية للمركبات القادمة من طريق رئيسة في حالة تقاطعها مع طريق فرعية"
    how = (
        "على (طريق عرق)، أثناء سير المركبة الأولى (بكب غمارتين 2008) بقيادة / يحي محمد علي خبراني، "
        "وفي المقابل / المسار الآخر تسير المركبة الثانية (بكب غمارتين 2014) بقيادة / ابراهيم عبده بن محمد سفياني. "
        "وبسبب (عدم إعطاء الأفضلية) من قبل قائد المركبة الأولى، وعدم سيطرة قائد المركبة الثانية على مركبته "
        "وفق السرعة النظامية وظروف الطريق بما يحقق السلامة العامة لمستخدمي الطريق، نتج عن ذلك تصادم بين "
        "المركبتين وجهاً لوجه. وبعد التصادم استمرت حركة المركبات وفق قوة الارتطام ثم استقرت في مواضعها "
        "النهائية الموضحة في الرسم الكروكي المرفق."
    )
    p1_reasons = "\n".join((
        "المادة (50) من نظام المرور.",
        "المادة (50) والفقرة (50/4/10) والفقرة (16) جدول (4).",
        INSURANCE_OWNER_DRIVER_LINE,
    ))
    p2_reasons = "\n".join((
        "المادة (50) والفقرة (50/2/4) من اللائحة.",
    ))
    actions = (
        "1- تم إسعاف المصابين عبر الهلال الأحمر إلى المستشفى، ومخاطبة المستشفى لتزويدنا بالتقرير الطبي الأولي والنهائي موضحاً به مدة الشفاء.\n"
        "2- تمت معاينة الموقع ونقل الجثمان إلى ثلاجة الموتى بالمستشفى.\n"
        "3- تم عمل خطاب كشف طبي على الجثمان للمتوفى وإرفاقه بأوراق المعاملة.\n"
        "4- تم إشعار ذوي المتوفى وطلب صك حصر الورثة والوكالة الشرعية لاستكمال الإجراءات النظامية."
    )
    parties = [
        {"الطرف": "الطرف الأول", "الاسم": "يحي محمد علي خبراني", "الهوية / الإقامة": "", "الهوية": "", "المشاركة": "سائق", "الحالة": "متوفي", "التأهيل": "مؤهل للقيادة"},
        {"الطرف": "الطرف الثاني", "الاسم": "ابراهيم عبده بن محمد سفياني", "الهوية / الإقامة": "", "الهوية": "", "المشاركة": "سائق", "الحالة": "مصاب", "التأهيل": "مؤهل للقيادة"},
        {"الطرف": "الطرف الثالث", "الاسم": "معاذ محمد علي خبراني", "الهوية / الإقامة": "", "الهوية": "", "المشاركة": "مرافق", "الحالة": "مصاب", "التأهيل": QUALIFICATION_EXEMPT},
    ]
    st.session_state[COMPANION_VEHICLE_MAP_KEY] = {
        "الطرف الثالث": 1,
        "معاذ محمد علي خبراني": 1,
    }
    vehicles = [
        {
            "الطرف": "الطرف الأول",
            "نوع المركبة": "بكب غمارتين (هايلوكس) موديل 2008",
            "رقم اللوحة": "أ ب أ 7894",
            "الرقم التسلسلي": "",
            "نوع الترخيص": "خصوصي",
            "التأمين": "غير مؤمنة",
            "ملكية المركبة": OWNERSHIP_DRIVER_IS_OWNER,
        },
        {
            "الطرف": "الطرف الثاني",
            "نوع المركبة": "بكب غمارتين (هايلوكس) موديل 2014",
            "رقم اللوحة": "أ ن و 7074",
            "الرقم التسلسلي": "",
            "نوع الترخيص": "خصوصي",
            "التأمين": "غير مؤمنة",
            "ملكية المركبة": OWNERSHIP_DRIVER_NOT_OWNER,
        },
    ]
    st.session_state[PERSISTED_VEHICLE_OWNERSHIP] = {
        "الطرف الأول": {
            "ownership": OWNERSHIP_DRIVER_IS_OWNER,
            "owner_name": "",
            "owner_id": "",
            "authorization": OWNER_AUTH_NONE,
        },
        "الطرف الثاني": {
            "ownership": OWNERSHIP_DRIVER_NOT_OWNER,
            "owner_name": "",
            "owner_id": "",
            "authorization": OWNER_AUTH_NONE,
        },
    }
    article_ids = ["art_50_sub_to_main", "art_50_2_4_vehicle_control", "art_8_c"]
    ratio = "75% الطرف الأول | 25% الطرف الثاني"
    st.session_state.update({
        "p1_acc_number": "6003519812",
        SAVED_ACC_NUMBER: "6003519812",
        "p1_acc_location": "طريق عرق",
        SAVED_ACC_LOCATION: "طريق عرق",
        "acc_loc_value": "طريق عرق",
        "p1_acc_cause": cause,
        SAVED_ACC_CAUSE: cause,
        "p1_acc_type": "تصادم مركبتين",
        "p1_acc_type_choice": "تصادم مركبتين",
        "p1_acc_weather": "صحو",
        "p1_acc_weather_choice": "صحو",
        "p1_acc_time": acc_time,
        "p1_acc_time_manual": acc_time,
        "p1_acc_time_h": "08",
        "p1_acc_time_m": "00",
        "p1_acc_time_p": "م",
        "hijri_date": hijri,
        "hijri_manual_date": hijri,
        "hijri_date_manual_in": hijri,
        "p1_acc_date": hijri,
        "p1_acc_year": "1448",
        "p1_acc_month": "06",
        "p1_acc_day": "20",
        "hijri_date_lux_y": 1448,
        "hijri_date_lux_m": 6,
        "hijri_date_lux_d": 20,
        "p1_acc_injuries": 2,
        "p1_acc_deaths": 1,
        "p1_parties_count": 3,
        "parties": parties,
        "vehicles": vehicles,
        "p1_parties_records": _clone_page1_value(parties),
        "p1_vehicles_records": _clone_page1_value(vehicles),
        "liability_ratio_select": ratio,
        SAVED_LIABILITY_RATIO_SELECT: ratio,
        "p1_ratio": 75,
        "p2_ratio": 25,
        "custom_p1_ratio": 75,
        "selected_articles": list(article_ids),
        "acc_nature_sel": "حادث مروري جسيم (وفاة)",
        "accident_nature": "حادث مروري جسيم (وفاة)",
        "rights_sel": RIGHTS_BOTH_PUBLIC_PRIVATE,
        "rights_status": RIGHTS_BOTH_PUBLIC_PRIVATE,
        "selected_actions_multi": [
            "5. حادث وفاة (إيداع الجثمان وتوقيف وإحالة للنيابة العامة)",
            "21. عمل خطاب كشف طبي على الجثمان للمتوفين",
            "23. إشعار ذوي المتوفى وطلب صك حصر الورثة والوكالة الشرعية",
            "27. تسليم المركبة لمالكها أو من ينوب عنه نظاماً",
        ],
        "_last_casualty_sig": (2, 1),
        "_liability_selected_articles_sig": tuple(article_ids),
    })
    for index, party in enumerate(parties, start=1):
        st.session_state[f"p1_party_name_{index}"] = party["الاسم"]
        st.session_state[f"p1_party_role_{index}"] = party["المشاركة"]
        st.session_state[f"p1_party_health_{index}"] = party["الحالة"]
        st.session_state[f"p1_party_qual_{index}"] = party["التأهيل"]
    for index, vehicle in enumerate(vehicles, start=1):
        st.session_state[f"p1_veh_type_{index}"] = vehicle["نوع المركبة"]
        st.session_state[f"p1_veh_plate_{index}"] = vehicle["رقم اللوحة"]
        st.session_state[f"p1_veh_reg_{index}"] = vehicle["نوع الترخيص"]
        st.session_state[f"p1_veh_ins_{index}"] = vehicle["التأمين"]
        st.session_state[f"p1_veh_own_{index}"] = vehicle.get("ملكية المركبة", OWNERSHIP_DRIVER_IS_OWNER)
    vault = st.session_state.get("_p1_vault")
    if not isinstance(vault, dict):
        vault = dict(ALL_PAGE1_DEFAULTS)
        st.session_state["_p1_vault"] = vault
    for key in (
        "p1_acc_number", "p1_acc_location", "p1_acc_cause", "p1_acc_type", "p1_acc_weather",
        "p1_acc_time", "hijri_date", "p1_acc_date", "p1_acc_year", "p1_acc_month", "p1_acc_day",
        "p1_acc_injuries", "p1_acc_deaths", "p1_parties_count", "p1_parties_records", "p1_vehicles_records",
    ):
        vault[key] = _clone_page1_value(st.session_state.get(key))
    _write_tab3_saved_text("technical_description", how, mark_manual=True)
    _write_tab3_saved_text("p1_reasons", p1_reasons, mark_manual=True)
    _write_tab3_saved_text("p2_reasons", p2_reasons, mark_manual=True)
    _write_araq_speed_defaults()
    st.session_state["_araq_speed_rule_once"] = True
    try:
        _sync_speed_violation_reasons(75, 25)
        p2_reasons = _read_tab3_saved_text("p2_reasons") or p2_reasons
    except Exception:
        pass
    try:
        _sync_insurance_8c_reasons(75, 25)
        p1_reasons = _read_tab3_saved_text("p1_reasons") or p1_reasons
        p2_reasons = _read_tab3_saved_text("p2_reasons") or p2_reasons
    except Exception:
        pass
    _write_saved_procedures(actions, mark_manual=True, bump_rev=False, sync_widget=True)
    _araq_actions = list(st.session_state.get("selected_actions_multi") or [])
    st.session_state[PREV_SELECTED_PROCS] = list(_araq_actions)
    st.session_state[PREV_ACTIONS_SELECTION] = list(_araq_actions)
    st.session_state["_procedures_once_append_done"] = True
    st.session_state[PERSISTED_ACCIDENT_CLASSIFICATION] = "حادث مروري جسيم (وفاة)"
    st.session_state[PERSISTED_RIGHTS_STATUS] = RIGHTS_BOTH_PUBLIC_PRIVATE
    st.session_state[PERSISTED_SELECTED_ACTIONS] = list(_araq_actions)
    st.session_state[PERSISTED_ACTIONS_FINAL_TEXT] = actions
    st.session_state[PERSISTED_ACTIONS_LOCKED] = True
    try:
        generated_results = _strip_results_lead_in(build_accident_results_text())
        if generated_results:
            _write_tab3_saved_text("accident_results", generated_results, mark_manual=False)
    except Exception:
        pass
    try:
        refresh_party_role_titles(parties=parties, vehicles=vehicles, force=True)
        p1_title = str(st.session_state.get("p1_title_input") or "قائد المركبة الأولى")
        p2_title = str(st.session_state.get("p2_role_select") or "قائد المركبة الثانية")
        liability_html = build_liability_section_html(p1_title, 75, p1_reasons, p2_title, 25, p2_reasons)
        st.session_state["liability_html"] = liability_html
        st.session_state[SAVED_OPINION_TEXT] = liability_html
        st.session_state["p2_title"] = p2_title
        st.session_state["tab3_content_fingerprint"] = compute_tab3_content_fingerprint()
        st.session_state["results_data_fingerprint"] = compute_results_data_fingerprint()
        st.session_state["law_selection_sig"] = tuple(article_ids)
    except Exception:
        pass
    try:
        _capture_persisted_tab_fields()
    except Exception:
        pass


def _maybe_seed_araq_accident_once() -> None:
    if "_araq_restored_once" in st.session_state:
        return
    st.session_state["_araq_restored_once"] = True
    if _accident_form_completely_empty():
        _seed_araq_accident_memory()


def _reset_new_accident():
    capture_sidebar_before_reset()
    keep_araq_once = "_araq_restored_once" in st.session_state
    keep_speed_rule = "_araq_speed_rule_once" in st.session_state
    preserved_auth = {
        key: st.session_state.get(key)
        for key in _AUTH_SESSION_KEYS
        if key in st.session_state
    }
    for draft_candidate in (get_draft_file_path(for_write=True), get_draft_file_path()):
        if os.path.exists(draft_candidate):
            try:
                os.remove(draft_candidate)
            except OSError:
                pass
    try:
        import bayyinah_persistence as _bp
        _bp.clear_full_workspace()
    except Exception:
        pass
    try:
        _clear_bayyinah_saved_state()
    except Exception:
        pass
    for key in list(st.session_state.keys()):
        del st.session_state[key]
    for key, value in preserved_auth.items():
        if value is not None:
            st.session_state[key] = value
    if keep_araq_once:
        st.session_state["_araq_restored_once"] = True
    if keep_speed_rule:
        st.session_state["_araq_speed_rule_once"] = True
    st.session_state["_BAYYINAH_SKIP_AUTOSAVE_"] = True
    st.session_state["_BAYYINAH_CLEAR_BROWSER_SKETCH_"] = True
    try:
        clear_permanent_form_data()
    except Exception:
        pass
    reset_page1_payload()
    st.session_state["_restore_perm_sidebar"] = True
    try:
        images_dir = _select_images_dir(st.session_state.get("active_dept_id"))
        for adopted_name in (
            "adopted_sketch.png",
            "adopted_sketch_uri.txt",
            "adopted_aerial_uri.txt",
            "adopted_aerial_state.json",
            "report_media_mode.txt",
        ):
            adopted = images_dir / adopted_name
            if adopted.is_file():
                adopted.unlink()
    except OSError:
        pass


def _rebuild_page1_vault_from_session() -> None:
    vault = dict(st.session_state.get("_p1_vault") or {})
    defaults = globals().get("ALL_PAGE1_DEFAULTS") or {}
    for key in defaults:
        if key in st.session_state:
            try:
                vault[key] = _clone_page1_value(st.session_state.get(key))
            except Exception:
                vault[key] = st.session_state.get(key)
    st.session_state["_p1_vault"] = vault
    st.session_state.pop("_p1_pending_load", None)


def _apply_pending_archive_actions() -> None:
    """استرجاع الأرشيف أو بدء ملف جديد قبل رسم التبويبات والودجات."""
    if st.session_state.pop("_pending_archive_new_file", False):
        _reset_new_accident()
        st.session_state.pop("_bayyinah_open_archive_id", None)
        init_and_restore_page1_state()
        _rebuild_page1_vault_from_session()
        st.session_state["_archive_flash"] = "تم بدء ملف حادث جديد."
        return
    pending_id = st.session_state.pop("_pending_archive_load_id", None)
    if pending_id in (None, ""):
        return
    try:
        record_id = int(pending_id)
    except (TypeError, ValueError):
        st.session_state["_archive_flash_error"] = "معرّف ملف الأرشيف غير صالح."
        return
    record = _bayyinah_persist.get_archive_record(record_id)
    if not record:
        st.session_state["_archive_flash_error"] = "تعذر العثور على الملف في أرشيف هذا القسم."
        return
    _reset_new_accident()
    _bayyinah_persist.apply_archive_payload(record.get("payload") or {})
    try:
        _normalize_session_party_vehicle_tables()
    except Exception:
        pass
    st.session_state["_bayyinah_open_archive_id"] = int(record["id"])
    _rebuild_page1_vault_from_session()
    try:
        perform_manual_save(show_toast=False)
    except Exception:
        try:
            _bayyinah_persist.save_full_workspace(reason="archive_open")
        except Exception:
            pass
    st.session_state["_archive_flash"] = f"تم فتح الملف رقم {record_id} من الأرشيف."


def render_bayyinah_archive_panel() -> None:
    """واجهة أرشيف ملفات بيّنة أعلى الواجهة الرئيسية."""
    try:
        _bayyinah_persist.init_archive_db()
    except Exception:
        pass
    flash = st.session_state.pop("_archive_flash", None)
    flash_error = st.session_state.pop("_archive_flash_error", None)
    open_id = st.session_state.get("_bayyinah_open_archive_id")
    with st.container(key="bayyinah_archive_panel"):
        if flash:
            st.success(str(flash))
        if flash_error:
            st.error(str(flash_error))
        archive_box = st.expander(
            "أرشيف ملفات بيّنة",
            expanded=False,
            key="_bayyinah_archive_expander",
            on_change="rerun",
        )
        if archive_box.open:
            with archive_box:
                if open_id:
                    st.caption(f"الملف المفتوح حالياً من الأرشيف: {open_id}")
                if st.session_state.pop("_pending_clear_archive_delete_confirm", False):
                    st.session_state.pop("_bayyinah_archive_delete_confirm", None)
                custom_title = st.text_input(
                    "عنوان الملف (اختياري)",
                    key="_bayyinah_archive_custom_title",
                    placeholder="يُولَّد تلقائياً من رقم الحادث والموقع إن تُرك فارغاً",
                )
                btn_save, btn_new, btn_delete = st.columns(3)
                with btn_save:
                    if st.button("حفظ / تحديث الملف في الأرشيف", key="_bayyinah_archive_save_btn", type="primary", width="stretch"):
                        try:
                            apply_page1_editor_deltas_to_session(write_disk=True)
                        except Exception:
                            pass
                        try:
                            perform_manual_save(show_toast=False)
                        except Exception:
                            pass
                        try:
                            saved_id = _bayyinah_persist.save_archive_record(
                                custom_title=custom_title,
                                open_archive_id=open_id,
                            )
                            st.session_state["_bayyinah_open_archive_id"] = int(saved_id)
                            st.session_state["_archive_flash"] = f"تم حفظ الملف في الأرشيف برقم {saved_id}."
                        except Exception as error:
                            st.session_state["_archive_flash_error"] = f"تعذر حفظ الأرشيف: {error}"
                        st.rerun()
                with btn_new:
                    if st.button("حادث جديد", key="_bayyinah_archive_new_btn", width="stretch"):
                        st.session_state["_confirm_archive_new"] = True
                        st.rerun()
                    if render_action_confirm(
                        "_confirm_archive_new",
                        "سيُمسح ملف الحادث الحالي غير المحفوظ. هل تريد بدء حادث جديد؟",
                        "تأكيد حادث جديد",
                        "_bayyinah_archive_new_yes",
                        "_bayyinah_archive_new_no",
                    ):
                        st.session_state["_pending_archive_new_file"] = True
                        st.rerun()
                with btn_delete:
                    confirm_delete = st.checkbox(
                        "تأكيد حذف الملف المحدد",
                        key="_bayyinah_archive_delete_confirm",
                    )
                    if st.button("حذف الملف المحدد من الأرشيف", key="_bayyinah_archive_delete_btn", width="stretch"):
                        if not confirm_delete:
                            st.warning("فعّل خانة التأكيد قبل حذف الملف من الأرشيف.")
                        else:
                            choice_label = str(st.session_state.get("_bayyinah_archive_open_choice") or "")
                            target_id = None
                            if choice_label:
                                try:
                                    target_id = int(str(choice_label).rsplit(" — ", 1)[-1])
                                except (TypeError, ValueError):
                                    target_id = None
                            if target_id is None and open_id:
                                target_id = int(open_id)
                            if not target_id:
                                st.warning("اختر ملفاً من القائمة قبل الحذف.")
                            elif _bayyinah_persist.delete_archive_record(int(target_id)):
                                if int(open_id or 0) == int(target_id):
                                    st.session_state.pop("_bayyinah_open_archive_id", None)
                                st.session_state["_archive_flash"] = f"تم حذف الملف رقم {target_id} من الأرشيف."
                                st.session_state["_pending_clear_archive_delete_confirm"] = True
                                st.rerun()
                            else:
                                st.error("تعذر حذف الملف من الأرشيف.")
                if st.button("جلب الملفات والمسودات السابقة", key="_bayyinah_archive_migrate_btn", width="stretch"):
                    try:
                        migrated = _bayyinah_persist.migrate_legacy_files_to_archive()
                        brought = int(migrated.get("inserted") or 0)
                        brought_numbers = "، ".join(str(item) for item in (migrated.get("inserted_accidents") or []))
                        st.session_state["_archive_flash"] = (
                            f"تم جلب {brought} ملفاً من الملفات والمسودات السابقة."
                            + (f" الأرقام: {brought_numbers}." if brought_numbers else "")
                        )
                    except Exception as error:
                        st.session_state["_archive_flash_error"] = f"تعذر جلب الملفات السابقة: {error}"
                    st.rerun()
                external_archive = st.file_uploader(
                    "استيراد من ملف خارجي (.db / .json)",
                    type=["db", "json", "sqlite"],
                    key="_bayyinah_archive_external_upload",
                    width="stretch",
                )
                if st.button("جلب بيانات الحوادث من الملف الخارجي", key="_bayyinah_archive_external_import_btn", width="stretch"):
                    if external_archive is None:
                        st.warning("اختر ملف .db أو .json قبل الاستيراد.")
                    else:
                        try:
                            imported = _bayyinah_persist.import_external_archive_bytes(
                                external_archive.getvalue(),
                                external_archive.name,
                            )
                            if imported.get("error"):
                                st.session_state["_archive_flash_error"] = str(imported["error"])
                            else:
                                brought = int(imported.get("inserted") or 0)
                                brought_numbers = "، ".join(str(item) for item in (imported.get("inserted_accidents") or []))
                                st.session_state["_archive_flash"] = (
                                    f"تم جلب {brought} ملفاً من الملف الخارجي."
                                    + (f" الأرقام: {brought_numbers}." if brought_numbers else "")
                                )
                            st.rerun()
                        except Exception as error:
                            st.session_state["_archive_flash_error"] = f"تعذر استيراد الملف الخارجي: {error}"
                            st.rerun()
                st.markdown("##### بحث في أرشيف ملفات بيّنة")
                query = st.text_input(
                    "بحث في أرشيف ملفات بيّنة",
                    key="_bayyinah_archive_query",
                    placeholder="العنوان أو رقم الحادث أو أسماء الأطراف",
                    label_visibility="collapsed",
                )
                rows = _bayyinah_persist.list_archive_records(query)
                if rows:
                    view = pd.DataFrame(rows)[
                        ["id", "title", "accident_number", "security_number", "party_names", "updated_at"]
                    ]
                    st.dataframe(
                        view,
                        hide_index=True,
                        width="stretch",
                        alt="أرشيف ملفات بيّنة المحفوظة",
                        column_config={
                            "id": "م",
                            "title": "عنوان الملف",
                            "accident_number": "رقم الحادث",
                            "security_number": "الرقم الأمني",
                            "party_names": "أسماء الأطراف",
                            "updated_at": "آخر تحديث",
                        },
                    )
                else:
                    st.info("لا توجد ملفات مطابقة في أرشيف هذا القسم.")
                st.markdown("##### فتح ملف محفوظ من الأرشيف")
                labels = [
                    f"{row.get('title') or 'ملف بيّنة'} — {row.get('accident_number') or 'بلا رقم'} — {row.get('id')}"
                    for row in rows
                ]
                mapping = {label: int(row["id"]) for label, row in zip(labels, rows)}
                if labels:
                    choice = st.selectbox(
                        "فتح ملف محفوظ من الأرشيف",
                        labels,
                        key="_bayyinah_archive_open_choice",
                        label_visibility="collapsed",
                    )
                    if st.button("فتح الملف المحدد من الأرشيف", key="_bayyinah_archive_open_btn", type="primary", width="stretch"):
                        st.session_state["_confirm_archive_open"] = True
                        st.session_state["_confirm_archive_open_id"] = mapping.get(choice)
                        st.rerun()
                    if render_action_confirm(
                        "_confirm_archive_open",
                        "فتح ملف الأرشيف يستبدل بيانات الحادث الحالية. هل تريد المتابعة؟",
                        "تأكيد فتح الملف",
                        "_bayyinah_archive_open_yes",
                        "_bayyinah_archive_open_no",
                    ):
                        st.session_state["_pending_archive_load_id"] = st.session_state.pop("_confirm_archive_open_id", None)
                        st.rerun()
                else:
                    st.caption("لا يوجد ملف لفتحه ضمن نتائج البحث الحالية.")


def _absorb_groq_env():
    """فحص خفيف لملف .env داخل مجلد التطبيق فقط — بلا مسح جذور السيرفر."""
    if os.getenv("GROQ_API_KEY"):
        return
    env_path = _APP_DIR / ".env"
    if not env_path.is_file():
        return
    try:
        text = env_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() != "GROQ_API_KEY":
            continue
        value = value.strip().strip('"').strip("'")
        if value:
            os.environ["GROQ_API_KEY"] = value
            return

def _arabic_font(size):
    for path in ARABIC_FONT_CANDIDATES:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()

@st.cache_data(show_spinner=False)
def get_base64_image(image_filename):
    name = Path(str(image_filename or "")).name
    if not name:
        return ""
    root = Path(__file__).resolve().parent
    path = next((item for item in (root / name, root / "assets" / name) if item.is_file()), None)
    if path is None:
        return ""
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}.get(path.suffix.lower(), "")
    if not mime:
        return ""
    try:
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError:
        return ""
    return f"data:{mime};base64,{encoded}"

SIGNATURES_DIR = _APP_DIR / ".bayyinah_signatures"
_SIGNATURE_ROLE_FILES = {
    "officer": ("signature.png", "signature.jpg", "signature.jpeg"),
    "supervisor": ("signature_supervisor.png", "signature_supervisor.jpg", "signature_supervisor.jpeg"),
    "manager": ("signature_manager.png", "signature_manager.jpg", "signature_manager.jpeg"),
}


def _clean_signature_image_bytes(raw: bytes) -> bytes:
    """حوّل الخلفية الفاتحة إلى شفافة واقصص الهوامش حول حبر التوقيع."""
    if not raw:
        return b""
    try:
        from PIL import Image
        image = Image.open(io.BytesIO(raw)).convert("RGBA")
    except Exception:
        return b""
    pixels = image.load()
    width, height = image.size
    for y in range(height):
        for x in range(width):
            red, green, blue, alpha = pixels[x, y]
            if alpha < 12:
                pixels[x, y] = (red, green, blue, 0)
                continue
            if red >= 232 and green >= 232 and blue >= 232:
                pixels[x, y] = (red, green, blue, 0)
            elif min(red, green, blue) >= 210 and max(red, green, blue) - min(red, green, blue) <= 18:
                pixels[x, y] = (red, green, blue, 0)
    bbox = image.getbbox()
    if bbox:
        pad = 4
        left = max(0, bbox[0] - pad)
        top = max(0, bbox[1] - pad)
        right = min(width, bbox[2] + pad)
        bottom = min(height, bbox[3] + pad)
        image = image.crop((left, top, right, bottom))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def _signature_candidate_paths(*names) -> list:
    paths = []
    for name in names:
        safe = Path(str(name or "")).name
        if not safe:
            continue
        paths.append(SIGNATURES_DIR / safe)
        paths.append(_APP_DIR / safe)
        paths.append(_APP_DIR / "assets" / safe)
    return paths


def _signature_data_url(*names):
    for path in _signature_candidate_paths(*names):
        if not path.is_file():
            continue
        try:
            cleaned = _clean_signature_image_bytes(path.read_bytes())
        except OSError:
            continue
        if not cleaned:
            found = get_base64_image(path.name)
            if found:
                return found
            continue
        encoded = base64.b64encode(cleaned).decode("ascii")
        return f"data:image/png;base64,{encoded}"
    return ""


def _save_uploaded_signature(uploaded, stem: str) -> bool:
    if uploaded is None:
        return False
    try:
        raw = uploaded.getvalue()
    except Exception:
        return False
    cleaned = _clean_signature_image_bytes(raw)
    if not cleaned:
        return False
    try:
        SIGNATURES_DIR.mkdir(parents=True, exist_ok=True)
        (SIGNATURES_DIR / f"{stem}.png").write_bytes(cleaned)
        return True
    except OSError:
        return False


def render_signature_setup_panel() -> None:
    """رفع تواقيع المعد والمشرف والمدير مع تنظيف الخلفية وقص الهوامش."""
    with st.expander("إعداد التواقيع المعتمدة", expanded=False):
        st.caption("تُحفظ الصور محلياً بعد تفريغ الخلفية وقص الهوامش. غياب أي ملف لا يوقف التقرير.")
        uploads = (
            ("توقيع المحقق / المعد", "signature", "sig_upload_officer"),
            ("توقيع المشرف / رئيس الحوادث", "signature_supervisor", "sig_upload_supervisor"),
            ("توقيع مدير القسم", "signature_manager", "sig_upload_manager"),
        )
        for label, stem, key in uploads:
            uploaded = st.file_uploader(
                label,
                type=["png", "jpg", "jpeg"],
                key=key,
                width="stretch",
            )
            marker = f"_sig_saved_{stem}"
            fingerprint = ""
            if uploaded is not None:
                fingerprint = f"{uploaded.name}:{getattr(uploaded, 'size', 0)}"
            if uploaded is not None and st.session_state.get(marker) != fingerprint:
                if _save_uploaded_signature(uploaded, stem):
                    st.session_state[marker] = fingerprint
                    st.success(f"تم حفظ {label} بعد تنظيف الخلفية وقص الهوامش.")
                else:
                    st.warning(f"تعذر حفظ {label}.")
            preview = _signature_data_url(f"{stem}.png", f"{stem}.jpg", f"{stem}.jpeg")
            if preview:
                st.image(preview, width=160, alt=label)

def _is_liability_preamble_line(raw: str) -> bool:
    """ديباجة الصندوق أو أسطر تمهيدية لا تُدرج كبنود أ/ب/ج."""
    text = str(raw or "").strip().lstrip("-•*⚠️ ").strip()
    if not text:
        return True
    if text.startswith("بناءً على المعاينة الفنية"):
        return True
    if text.startswith("بعد المعاينة واستكمال إجراءات الاستدلال"):
        return True
    if text.startswith("تنبيه نظامي"):
        return True
    if text.startswith("وعليه يوصى"):
        return True
    # ديباجة المادة 60 المكررة داخل البنود
    if re.search(r"استناداً\s*إلى\s*المادة\s*\(\s*60\s*\)", text) and re.search(r"60\s*/\s*2", text):
        if "لعدم" not in text and "؛" not in text and "والتي تنص" not in text:
            return True
    if text.startswith("استناداً إلى") and "القرائن الفنية" in text:
        return True
    if text.startswith("تتحدد المسؤولية على النحو") or "تتحدد مسؤولية الحادث على النحو" in text:
        return True
    # سطر الطرف الأول في الرأي — قديم أو الصيغة المطبوعة الحالية
    if re.search(r"(?:أولاً|ثانياً)\s*:\s*تحديد المسؤولية بنسبة\s*\(", text):
        return True
    if "تحديد المسؤولية بنسبة" in text and (
        "وذلك للمخالفات النظامية الآتية" in text or "وإخلاء مسؤوليته من الحادث" in text
    ):
        return True
    if "تقع مسؤولية الحادث على" in text and (
        "لمخالفته الأحكام النظامية الآتية" in text or "وذلك للمخالفات النظامية الآتية" in text
    ):
        return True
    if "لا تقع مسؤولية في الحادث على" in text and "وتُخلى مسؤوليته من الحادث" in text:
        return True
    if "يُعفى" in text and "من أي مسؤولية تجاه الحادث المروري" in text:
        return True
    return False

def _admin_violation_lines_for_zero_ratio(
    party_title: str,
    reasons_text: str,
    selected_ids=None,
    party_index: int = None,
    party_row: dict = None,
) -> list:
    """مخالفة إدارية مستقلة — رخصة/تأمين/المادة 77؛ تسقط عن المتوفى وفق (79/2)."""
    parties = list(st.session_state.get("parties") or [])
    party = party_row or _resolve_party_for_liability_slot(party_title, party_index=party_index, parties=parties)
    display_name = (party.get("الاسم") if party else "") or party_title or "الطرف"
    title = html.escape(str(display_name))
    blob = str(reasons_text or "")
    ids = set(selected_ids or [])
    aliases = globals().get("_TRAFFIC_ARTICLE_ID_ALIASES") or {}
    for old_id, new_id in aliases.items():
        if old_id in ids:
            ids.add(new_id)

    role = (party.get("المشاركة") if party else "") or ""
    health = str((party or {}).get("الحالة") or "").strip().replace("ى", "ي")
    is_deceased = ("متوف" in health) or health in ("وفاة", "متوفي")
    is_non_driver = bool(party) and (
        _is_non_driver_role(role)
        or (party.get("التأهيل") == QUALIFICATION_EXEMPT)
    )
    is_unqualified_driver = _is_unqualified_driver_party(party)
    is_qualified_driver = _is_qualified_driver_party(party)

    try:
        slot_veh = _vehicle_for_liability_slot(int(party_index or 0))
    except Exception:
        slot_veh = {}
    if not slot_veh:
        try:
            plabel = str((party or {}).get("الطرف") or "").strip()
            for veh in list(st.session_state.get("vehicles") or []):
                if not isinstance(veh, dict):
                    continue
                vparty = str(veh.get("الطرف") or "").strip()
                if plabel and vparty == plabel:
                    slot_veh = veh
                    break
                if party_index:
                    want = "الطرف الأول" if int(party_index) == 1 else "الطرف الثاني"
                    if vparty == want or vparty == f"الطرف {int(party_index)}":
                        slot_veh = veh
                        break
        except Exception:
            slot_veh = {}
    ins_uninsured = _vehicle_is_uninsured(slot_veh)
    driver_is_owner = _vehicle_driver_is_owner(slot_veh)

    lines = []
    is_expired = bool(party) and _is_expired_license_driver(party) and not is_non_driver

    def _expired_admin_line() -> str:
        return (
            f"• ثبتت مخالفة إدارية مستقلة على ({title}) بالقيادة برخصة قيادة صلاحيتها منتهية "
            f"وفق المادة (33) من نظام المرور والفقرة (9) من جدول المخالفات رقم (3) الملحق به، "
            f"وهي مخالفة إدارية مستقلة لا علاقة سببية لها بوقوع الحادث وفق الفقرة (60/1) من اللائحة التنفيذية، "
            f"ولا تؤثر على إعفائه من مسؤولية الحادث (0%)."
        )

    if is_deceased:
        lines.append(
            f"• بالنسبة لـ({title}): تسقط المخالفات المرورية الإدارية بوفاة المخالف بموجب المادة (79/2) من نظام المرور، "
            "مع بقاء المسؤولية في الحقوق الخاصة وفق الوجه الشرعي والنظامي."
        )
        if is_expired:
            lines.append(_expired_admin_line())
        speed_line = _speed_violation_line_for_slot(int(party_index or 0))
        if speed_line:
            lines.append(f"• {speed_line}")
        return lines

    has_32 = bool(is_unqualified_driver and not is_non_driver and not is_qualified_driver)
    if has_32:
        lines.append(
            f"• ثبتت مخالفة إدارية مستقلة على ({title}) بقيادة المركبة قبل الحصول على رخصة القيادة اللازمة "
            f"وفق المادة (32) من نظام المرور والفقرة (11) من جدول المخالفات رقم (5) الملحق به، "
            f"وهي مخالفة إدارية مستقلة لا علاقة سببية لها بوقوع الحادث وفق الفقرة (60/1) من اللائحة التنفيذية، "
            f"ولا تؤثر على إعفائه من مسؤولية الحادث (0%)."
        )
        if "art_77" in ids or re.search(r"المادة\s*\(\s*77\s*\)", blob):
            lines.append(
                f"• يُشار إلى مسؤولية مالك المركبة أو المسؤول عن قيادتها أو حائزها وفق المادة (77) "
                f"(غرامة 1000–2000 ريال والتضامن في المسؤولية المادية وفقاً لتقدير المحكمة المختصة) "
                f"عند السماح لـ({title}) بقيادتها دون رخصة."
            )

    if not is_non_driver and party:
        has_8c = driver_is_owner and (
            "art_8_c" in ids
            or re.search(r"المادة\s*\(\s*8\s*/\s*ج\s*\)|8/ج", blob) is not None
            or ins_uninsured
        )
        if is_expired:
            lines.append(_expired_admin_line())
        speed_line = _speed_violation_line_for_slot(int(party_index or 0))
        if speed_line:
            lines.append(f"• {speed_line}")
        has_33 = (not has_32) and (not is_expired) and (
            "art_33" in ids
            or "art_33_carry" in ids
            or (
                re.search(r"المادة\s*\(\s*33\s*\)", blob) is not None
                and "صلاحيتها منتهية" not in blob
            )
        )
        if has_8c and ins_uninsured and driver_is_owner:
            lines.append(
                f"• ثبتت مخالفة إدارية مستقلة على ({title}) بعدم وجود تأمين سارٍ للمركبة "
                f"وفق المادة (8/ج) من نظام المرور والفقرة (3) من جدول المخالفات رقم (1) الملحق به، "
                f"وهي مخالفة إدارية مستقلة لا علاقة سببية لها بوقوع الحادث وفق الفقرة (60/1) من اللائحة التنفيذية، "
                f"ولا تؤثر على إعفائه من مسؤولية الحادث (0%)."
            )
        if has_33:
            lines.append(
                f"• ثبتت مخالفة إدارية مستقلة على ({title}) تتعلق برخصة القيادة وفق المادة (33) من نظام المرور "
                f"(انتهاء الصلاحية و/أو عدم الحمل مع الاعتداد بالرخصة الرقمية)، "
                f"وهي مخالفة إدارية مستقلة لا علاقة سببية لها بوقوع الحادث وفق الفقرة (60/1) من اللائحة التنفيذية، "
                f"ولا تؤثر على إعفائه من مسؤولية الحادث (0%)."
            )
    return lines

_LIABILITY_RATIO_CODE_SKIP = frozenset({
    "100", "75", "25", "0", "60", "60/1", "60/2", "60/3", "60/2/1", "60/2/2", "60/2/3",
})


def _extract_statute_codes_from_text(raw) -> list[str]:
    """استخراج أرقام المواد/الفقرات من نص عربي (للتنظيف فقط — لا لإقحام مواد في الإدانة)."""
    rx_tbl = r"(?:الفقرة\s*\(\d+\)\s*من\s*)?جدول(?:\s+المخالفات)?(?:\s+رقم)?\s*\(?[0-9/]+\)?"
    s = re.sub(rx_tbl, " ", str(raw or ""))
    out: list[str] = []
    pat = r"(?:المادة|المادتان|المادتين|المواد|اللائحة|الفقرة)\s*((?:\s*(?:و|،|,)?\s*\(?\d+(?:/(?:[0-9]+|[أ-ي]))*\)?)+)"
    for m in re.finditer(pat, s):
        for k in re.findall(r"\d+(?:/(?:[0-9]+|[أ-ي]))*", m.group(1)):
            if k not in _LIABILITY_RATIO_CODE_SKIP and k not in out:
                out.append(k)
    for m in re.finditer(r"\b(\d+(?:/\d+){2,})\b", s):
        if m.group(1) not in _LIABILITY_RATIO_CODE_SKIP and m.group(1) not in out:
            out.append(m.group(1))
    return out


def _statute_codes_from_selected_articles(selected_ids=None) -> list[str]:
    """المصدر الحصري لمواد الإدانة: statuteKeys (أو code فقط) للخيارات المحددة في القائمة."""
    try:
        if selected_ids is not None:
            selected_ids = expand_article_ids(selected_ids)
        else:
            selected_ids = expand_article_ids(st.session_state.get("selected_articles") or [])
    except Exception:
        pass
    ids = list(selected_ids if selected_ids is not None else (st.session_state.get("selected_articles") or []))
    art_map = globals().get("TRAFFIC_LAW_BY_ID") or {}
    if not art_map:
        raw = globals().get("TRAFFIC_LAW_ARTICLES") or []
        if isinstance(raw, dict):
            art_map = raw
        else:
            art_map = {
                str(x.get("id") or "").strip(): x
                for x in raw
                if isinstance(x, dict) and str(x.get("id") or "").strip()
            }
    out: list[str] = []
    for sid in ids:
        ks = str(sid or "").strip()
        alias_map = globals().get("_TRAFFIC_ARTICLE_ID_ALIASES") or {}
        ks = str(alias_map.get(ks, ks)).strip()
        art = art_map.get(ks) if isinstance(art_map, dict) else None
        if not isinstance(art, dict):
            continue
        keys = art.get("statuteKeys")
        if isinstance(keys, (list, tuple)) and keys:
            for key in keys:
                code = str(key or "").strip()
                if code and code not in _LIABILITY_RATIO_CODE_SKIP and code not in out:
                    out.append(code)
            continue
        # لا تمسح كل حقول الخيار (label/opinion) حتى لا تُقحم مواد مذكورة عرضاً
        for code in _extract_statute_codes_from_text(str(art.get("code") or "")):
            if code not in out:
                out.append(code)
    return out


def _prune_conviction_reasons_to_allowed(text: str, allowed_codes: set[str]) -> str:
    """احذف من نص أسباب الإدانة الأسطر التي تسند مواداً لم تَعُد مختارة في القائمة."""
    allowed = set(allowed_codes or set())
    lines_out = []
    for line in str(text or "").splitlines():
        raw = str(line or "")
        codes = _extract_statute_codes_from_text(raw)
        if _reason_line_is_expired_license(raw) or _reason_line_is_speed_excess(raw):
            lines_out.append(raw)
            continue
        if not codes:
            lines_out.append(raw)
            continue
        disallowed = [c for c in codes if c not in allowed]
        if not disallowed:
            lines_out.append(raw)
            continue
        # أسطر إسناد مواد فقط: احذفها إن لم يبقَ أي كود مسموح
        allowed_in_line = [c for c in codes if c in allowed]
        if not allowed_in_line:
            continue
        lines_out.append(raw)
    return "\n".join(lines_out).strip()


def sync_liability_reasons_to_selected_articles(selected_ids=None) -> None:
    """عند تغيّر قائمة المواد: أزل من أسباب الإدانة المخزّنة أي مواد لم تَعُد مختارة."""
    ids = list(selected_ids if selected_ids is not None else (st.session_state.get("selected_articles") or []))
    sig = tuple(ids)
    if st.session_state.get("_liability_selected_articles_sig") == sig:
        return
    allowed = set(_statute_codes_from_selected_articles(ids))
    for field_id in ("p1_reasons", "p2_reasons"):
        try:
            current = _read_tab3_saved_text(field_id)
        except Exception:
            current = str(st.session_state.get(field_id) or "")
        pruned = _prune_conviction_reasons_to_allowed(current, allowed)
        if pruned != str(current or "").strip():
            try:
                manual = _tab3_text_is_manual(field_id)
            except Exception:
                manual = False
            try:
                _write_tab3_saved_text(field_id, pruned, mark_manual=manual)
            except Exception:
                st.session_state[field_id] = pruned
    # أعد بناء HTML الرأي من المصدر الحصري عند الدورة التالية
    st.session_state.pop("liability_html", None)
    st.session_state.pop(SAVED_OPINION_TEXT, None)
    st.session_state["_liability_selected_articles_sig"] = sig



def _accident_involves_pedestrians() -> bool:
    """هل الحادث دهس أو فيه طرف ماشٍ/مشاة؟"""
    acc_type = str(
        st.session_state.get("p1_acc_type_choice")
        or st.session_state.get("p1_acc_type")
        or ""
    ).strip()
    if "دهس" in acc_type or "مشاة" in acc_type or "ماشي" in acc_type or "ماشٍ" in acc_type:
        return True
    for p in list(st.session_state.get("parties") or []):
        if not isinstance(p, dict):
            continue
        if _is_pedestrian_party(p):
            return True
        role = str(p.get("المشاركة") or "")
        if any(x in role for x in ("مشاة", "عابر", "ماشي", "ماشٍ")):
            return True
    return False


def _weather_is_hazardous_for_speed() -> bool:
    """أذكر الضباب/المطر/العواصف الرملية فقط إن كانت حالة الطقس المدخلة كذلك فعلاً."""
    w = str(
        st.session_state.get("p1_acc_weather_choice")
        or st.session_state.get("p1_acc_weather")
        or ""
    ).strip()
    return any(x in w for x in ("ضباب", "مطر", "أمطار", "غبار", "عاصف", "عواصف", "رمال", "رملية"))


def _parse_violation_table_from_label(label: str) -> tuple[str, str]:
    """استخرج (رقم الفقرة، رقم الجدول) من تسمية المادة إن وُجدت."""
    text = str(label or "")
    m = re.search(r"الفقرة\s*\(?\s*(\d+)\s*\)?\s*من\s*جدول(?:\s+المخالفات)?(?:\s+رقم)?\s*\(?\s*(\d+)\s*\)?", text)
    if m:
        return m.group(1), m.group(2)
    m2 = re.search(r"جدول(?:\s+المخالفات)?(?:\s+رقم)?\s*\(?\s*(\d+)\s*\)?", text)
    if m2:
        return "", m2.group(1)
    return "", ""


def _literal_statute_line_for_article(art: dict) -> str:
    """سطر إدانة بالصيغة الإلزامية: [إسناد]، والتي تنص على: ( [نص رسمي] )."""
    if not isinstance(art, dict):
        return ""
    try:
        line = format_official_conviction_line(art)
    except Exception:
        line = ""
    if line:
        return str(line).strip()
    compact = str(art.get("compactConviction") or "").strip()
    if compact and "والتي تنص على:" in compact:
        return re.sub(r"\s+", " ", compact).strip()
    return ""


def _literal_conviction_texts(selected_ids=None) -> list[str]:
    """بنود إدانة حرفية للمواد التي اختارها المستخدم فقط (مع فصل المدمج القديم)."""
    raw_ids = list(selected_ids if selected_ids is not None else (st.session_state.get("selected_articles") or []))
    try:
        ids = list(expand_article_ids(raw_ids))
    except Exception:
        aliases = globals().get("_TRAFFIC_ARTICLE_ID_ALIASES") or {}
        ids = []
        for raw in raw_ids:
            aid = str(aliases.get(str(raw or "").strip(), str(raw or "").strip()) or "").strip()
            if aid and aid not in ids:
                ids.append(aid)
    art_map = globals().get("TRAFFIC_LAW_BY_ID") or {}
    out: list[str] = []
    seen_ids: set[str] = set()
    seen_text: set[str] = set()
    for aid in ids:
        if not aid or aid in seen_ids:
            continue
        seen_ids.add(aid)
        art = art_map.get(aid) if isinstance(art_map, dict) else None
        if not isinstance(art, dict):
            continue
        line = _literal_statute_line_for_article(art)
        if not line:
            continue
        try:
            parts = list(split_pipe_conviction_text(line))
        except Exception:
            parts = [line]
        for part in parts:
            part = str(part or "").strip()
            if not part or "|" in part:
                continue
            fp = _liability_fingerprint(part)
            if not fp or fp in seen_text:
                continue
            seen_text.add(fp)
            seen_text.add(_normalize_liability_seen_key(part))
            out.append(part)
    return out


def _compact_conviction_texts(selected_ids=None) -> list[str]:
    """توافق خلفي: يُرجع النصوص الحرفية دون اختصار أو مواد غير مختارة."""
    return _literal_conviction_texts(selected_ids)


def _is_bare_statute_cite_line(text: str) -> bool:
    """سطر إسناد أصم: يذكر مادة/فقرة دون علة المخالفة."""
    t = str(text or "").strip()
    if not t:
        return False
    if _is_liability_preamble_line(t):
        return True
    has_cite = bool(re.search(r"(?:المادة|المادتان|المادتين|المواد|الفقرة|الفقرتان|الفقرات|اللائحة)\s*\(", t))
    if not has_cite:
        return False
    # مكتمل بالصيغة الإلزامية الجديدة أو أي تتمة نصية
    if "والتي تنص على:" in t:
        return False
    if "؛" in t or "والتي تنص" in t or re.search(r"[؛:]\s*ل", t):
        return False
    if re.search(r"(?:^|\s)لعدم\s", t) or re.search(r"(?:^|\s)ل(?:عدم|قياد|تجاوز|انحر|استعم)", t):
        return False
    # «استناداً إلى المادة...» بلا تتمة = أصم
    if t.startswith("استناداً إلى") or t.startswith("مخالفة المادة") or t.startswith("تطبيق المادة"):
        return True
    # إسناد فقط بلا فعل علة
    if has_cite and len(t) < 160 and "لعدم" not in t and "؛" not in t:
        return True
    return False


def _match_article_for_bare_cite(text: str):
    """اربط سطر إسناد أصم بأقرب مادة في TRAFFIC_LAW_ARTICLES."""
    codes = _extract_statute_codes_from_text(text)
    if not codes:
        return None
    art_map = globals().get("TRAFFIC_LAW_BY_ID") or {}
    articles = list(art_map.values()) if isinstance(art_map, dict) else list(globals().get("TRAFFIC_LAW_ARTICLES") or [])
    best, best_score = None, -1
    code_set = set(codes)
    for art in articles:
        if not isinstance(art, dict):
            continue
        keys = [str(k).strip() for k in (art.get("statuteKeys") or []) if str(k).strip()]
        if not keys:
            continue
        score = len(code_set.intersection(keys))
        # فضّل تطابقاً على فقرات دقيقة
        score += sum(2 for k in keys if k in code_set and "/" in k)
        if score > best_score:
            best, best_score = art, score
    return best if best_score > 0 else None


def _complete_bare_statute_line(text: str) -> str:
    """أكمل سطر الإسناد الأصم بنص نظامي كامل أو احذفه إن تعذّر."""
    art = _match_article_for_bare_cite(text)
    if not art:
        return ""
    return _literal_statute_line_for_article(art)


def _is_legacy_liability_conviction_line(text: str) -> bool:
    """بند قديم بأسلوب «؛ لعدم...» أو بلا صيغة «والتي تنص على»."""
    t = str(text or "").strip()
    if not t:
        return False
    if "والتي تنص على:" in t:
        return False
    if "؛ ل" in t or "؛ل" in t or "؛ لعدم" in t:
        return True
    if re.search(r"(?:المادة|المادتان|المواد|الفقرة).+ملحق بالنظام", t) and "والتي تنص على:" not in t:
        return True
    return False


def sanitize_liability_reason_lines(reasons_text: str) -> list[str]:
    """نظّف بنود الأسباب: احذف الديباجة، وحوّل الصيغة القديمة، وأكمل الأسطر الصمّاء."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in str(reasons_text or "").splitlines():
        ln = str(raw or "").strip()
        ln = re.sub(r"^[-•*]+\s*", "", ln)
        ln = re.sub(r"^[أ-ي]\s*[.\)\-]\s*", "", ln)
        ln = re.sub(r"^\d+\s*[.\)\-]\s*", "", ln)
        # صحّح مرجع اللائحة القديم 8/4 → 8/1/4 في المسودات المخزّنة
        ln = re.sub(r"\(8/4\)", "(8/1/4)", ln)
        ln = re.sub(r"اللائحة\s*\(8/4\)", "اللائحة (8/1/4)", ln)
        ln = re.sub(r"الفقرة\s*\(8/4\)", "الفقرة (8/1/4)", ln)
        ln = ln.strip()
        if not ln or _is_liability_preamble_line(ln):
            continue
        if _is_legacy_liability_conviction_line(ln) or _is_bare_statute_cite_line(ln):
            completed = _complete_bare_statute_line(ln)
            if completed:
                ln = completed
            elif _is_bare_statute_cite_line(ln):
                continue
        if ln.startswith("مخالفة المادة") or ln.startswith("مخالفة الماد") or ln.startswith("استناداً إلى"):
            completed = _complete_bare_statute_line(ln)
            if completed:
                ln = completed
            elif _is_bare_statute_cite_line(ln) or ln.startswith("استناداً إلى"):
                continue
        ln = re.sub(r"\s+", " ", ln).strip()
        try:
            parts = list(split_pipe_conviction_text(ln))
        except Exception:
            parts = [ln]
        for part in parts:
            part = str(part or "").strip()
            if not part:
                continue
            # إن بقي إسناد مزدوج أو | أعد الشطر مرة أخرى
            if "|" in part or "الفقرتان" in part or "والفقرتان" in part:
                try:
                    sub_parts = list(split_pipe_conviction_text(part))
                except Exception:
                    sub_parts = [p.strip() for p in part.split("|") if p.strip()] or [part]
                for sub in sub_parts:
                    _append_sanitized_line(out, seen, sub)
                continue
            _append_sanitized_line(out, seen, part)
    return out


def _append_sanitized_line(out: list, seen: set, ln: str) -> None:
    ln = re.sub(r"\s+", " ", str(ln or "")).strip()
    if not ln:
        return
    # لا تُبقِ عنوان «والفقرتان» في بند مطبوع
    if "الفقرتان" in ln or "والفقرتان" in ln:
        try:
            fixed = list(split_pipe_conviction_text(ln))
        except Exception:
            fixed = []
        if fixed:
            for part in fixed:
                part = str(part or "").strip()
                if part and "الفقرتان" not in part and "والفقرتان" not in part:
                    _append_sanitized_line(out, seen, part)
            return
        return
    if "|" in ln:
        return
    if "والتي تنص على:" in ln:
        if not ln.endswith(").") and not ln.endswith(")"):
            ln = ln.rstrip(".") + "."
        if ln.endswith(")") and not ln.endswith(")."):
            ln = ln + "."
    elif not ln.endswith((".", "»", ")")):
        ln = ln + "."
    key = _normalize_liability_seen_key(ln)
    fp = _liability_fingerprint(ln)
    if key in seen or (fp and fp in seen):
        return
    seen.add(key)
    if fp:
        seen.add(fp)
    out.append(ln)


def _reason_lines_from_text(reasons_text: str) -> list[str]:
    return sanitize_liability_reason_lines(reasons_text)


def sanitize_and_store_liability_reasons(field_id: str) -> str:
    """عند التحميل/الطباعة: نظّف المسودة المخزّنة للطرف إن احتوت ديباجة أو أسطر صمّاء."""
    if field_id not in ("p1_reasons", "p2_reasons"):
        return _read_tab3_saved_text(field_id)
    raw = _read_tab3_saved_text(field_id)
    cleaned_lines = sanitize_liability_reason_lines(raw)
    cleaned = "\n".join(cleaned_lines)
    if cleaned != str(raw or "").strip():
        manual = _tab3_text_is_manual(field_id)
        _write_tab3_saved_text(field_id, cleaned, mark_manual=True if manual else None)
        _bump_tab3_text_rev(field_id)
    return cleaned


def build_liability_section_html(p1_title, p1_ratio, p1_reasons, p2_title, p2_ratio, p2_reasons):
    # نظّف المسودات القديمة (ديباجة مكررة / إسناد أصم) ثم أزل التكرار نهائياً قبل البناء
    try:
        p1_reasons = "\n".join(
            _dedupe_liability_lines(sanitize_liability_reason_lines(p1_reasons))
        )
        p2_reasons = "\n".join(
            _dedupe_liability_lines(sanitize_liability_reason_lines(p2_reasons))
        )
    except Exception:
        p1_reasons = str(p1_reasons or "")
        p2_reasons = str(p2_reasons or "")
    # أولاً/ثانياً للأطراف فقط — مواد المدان تُرقَّم بحروف أ. ب. ج. مع إزاحة
    party_ords = ("أولاً", "ثانياً")
    letter_marks = (
        "أ", "ب", "ج", "د", "هـ", "و", "ز", "ح", "ط", "ي",
        "ك", "ل", "م", "ن", "س", "ع", "ف", "ص", "ق", "ر",
        "ش", "ت", "ث", "خ", "ذ", "ض", "ظ", "غ",
    )
    p1_ratio, p2_ratio = int(p1_ratio or 0), int(p2_ratio or 0)
    t1_def, t2_def = "قائد المركبة الأولى", "قائد المركبة الثانية"
    safe_p1_title = html.escape(str(p1_title or t1_def).strip())
    safe_p2_title = html.escape(str(p2_title or t2_def).strip())

    def _unlic(idx, t_str):
        ts = str(t_str or "").strip()
        drv = ts.split("/", 1)[1].strip() if "/" in ts else ts
        lbl = "الطرف الأول" if int(idx) == 1 else "الطرف الثاني"

        cand_rows = []
        p_main = st.session_state.get("parties")
        if isinstance(p_main, list):
            cand_rows.extend([r for r in p_main if isinstance(r, dict)])
        elif hasattr(p_main, "to_dict"):
            try:
                cand_rows.extend(p_main.to_dict("records"))
            except Exception:
                pass

        for k_s, v_s in list(st.session_state.items()):
            if k_s == "parties":
                continue
            if hasattr(v_s, "to_dict"):
                try:
                    recs = v_s.to_dict("records")
                    if recs and isinstance(recs[0], dict) and any(x in recs[0] for x in ("دليل القيادة", "الأهلية", "نوع المشاركة", "الاسم")):
                        cand_rows.extend(recs)
                except Exception:
                    pass
            elif isinstance(v_s, list) and v_s and isinstance(v_s[0], dict):
                if any(x in v_s[0] for x in ("دليل القيادة", "الأهلية", "نوع المشاركة", "الاسم")):
                    cand_rows.extend([r for r in v_s if isinstance(r, dict)])

        matched_row = None
        if drv:
            drv_tokens = [w for w in drv.split() if len(w) >= 3]
            for r in cand_rows:
                nm = str(r.get("الاسم") or r.get("اسم الطرف") or "").strip()
                if not nm:
                    continue
                if nm == drv or nm in drv or drv in nm or (len(drv_tokens) >= 2 and all(t in nm for t in drv_tokens[:2])):
                    matched_row = r
                    break

        if matched_row is None:
            for r in cand_rows:
                pl = str(r.get("الأطراف") or r.get("الطرف") or "").strip()
                if pl == lbl:
                    matched_row = r
                    break

        if isinstance(matched_row, dict):
            role_v = str(
                matched_row.get("المشاركة")
                or matched_row.get("نوع المشاركة")
                or matched_row.get("الصفة")
                or ""
            ).strip()
            qual_v = " ".join(
                str(matched_row.get(k) or "").strip()
                for k in ("التأهيل", "دليل القيادة", "الأهلية", "حالة الرخصة", "رخصة القيادة")
            ).strip()
            if any(x in role_v for x in ("راكب", "مشاة", "عابر")) or "لا يُطلب" in qual_v or "لا يطلب" in qual_v:
                return False
            if "غير مؤهل" in qual_v:
                return True
            if "مؤهل" in qual_v:
                return False

        for k_s, v_s in list(st.session_state.items()):
            if isinstance(v_s, dict) and "edited_rows" in v_s and isinstance(v_s["edited_rows"], dict):
                ed = v_s["edited_rows"].get(int(idx) - 1) or v_s["edited_rows"].get(str(int(idx) - 1))
                if isinstance(ed, dict):
                    role_ed = str(
                        ed.get("المشاركة") or ed.get("نوع المشاركة") or ed.get("الصفة") or ""
                    ).strip()
                    if any(x in role_ed for x in ("راكب", "مشاة", "عابر")):
                        return False
                    q_ed = str(
                        ed.get("التأهيل") or ed.get("دليل القيادة") or ed.get("الأهلية") or ""
                    ).strip()
                    if "غير مؤهل" in q_ed:
                        return True
                    if "مؤهل" in q_ed:
                        return False

        return False

    def _party_is_deceased(title_html: str, idx: int) -> bool:
        raw = html.unescape(str(title_html or ""))
        parties = list(st.session_state.get("parties") or [])
        row = None
        try:
            row = _resolve_party_for_liability_slot(raw, party_index=idx, parties=parties)
        except Exception:
            row = None
        if not isinstance(row, dict) and 0 <= idx - 1 < len(parties) and isinstance(parties[idx - 1], dict):
            row = parties[idx - 1]
        health = str((row or {}).get("الحالة") or "").strip().replace("ى", "ي")
        return ("متوف" in health) or health in ("وفاة", "متوفي")

    def _conviction_lis(
        reasons_text: str,
        unlic: bool,
        *,
        field_id: str = "",
        allow_article_fallback: bool = True,
        expired: bool = False,
        include_owner_insurance: bool = False,
    ) -> str:
        # المصدر: نص حقل الأسباب بعد التنظيف وإزالة التكرار (بدون ديباجة أو أسطر صمّاء)
        texts = _dedupe_liability_lines(sanitize_liability_reason_lines(reasons_text))
        if not texts:
            manual = bool(field_id) and _tab3_text_is_manual(field_id)
            saved_exists = bool(field_id) and (
                (TAB3_LOCKED_TEXT_BY_ID.get(field_id) or {}).get("saved") in st.session_state
            )
            if allow_article_fallback and not manual and not (
                saved_exists and not str(reasons_text or "").strip()
            ):
                texts = list(_literal_conviction_texts(st.session_state.get("selected_articles") or []))
                texts = _dedupe_liability_lines(sanitize_liability_reason_lines("\n".join(texts)))
        # مخالفات السائق الشخصية لا تتضمن 8/ج إلا إذا كان السائق هو المالك
        texts = [t for t in texts if not _reason_line_is_insurance_8c(t)]
        if unlic:
            art32 = (globals().get("TRAFFIC_LAW_BY_ID") or {}).get("art_32")
            lic_line = _literal_statute_line_for_article(art32) if isinstance(art32, dict) else (
                "المادة (32) من نظام المرور والفقرة (11) من جدول المخالفات رقم (5) الملحق بالنظام؛ "
                "لقيادة المركبة قبل الحصول على رخصة القيادة اللازمة."
            )
            if lic_line and not any("المادة (32)" in t for t in texts):
                texts.append(lic_line if lic_line.endswith(".") else lic_line + ".")
            texts = _dedupe_liability_lines(texts)
        if expired:
            if not any(_reason_line_is_expired_license(t) for t in texts):
                texts.append(EXPIRED_LICENSE_OFFICIAL_LINE)
            texts = _dedupe_liability_lines(texts)
        if include_owner_insurance:
            if not any(_reason_line_is_insurance_8c(t) for t in texts):
                texts.append(INSURANCE_OWNER_DRIVER_LINE)
            texts = _dedupe_liability_lines(texts)
        if field_id in ("p1_reasons", "p2_reasons"):
            speed_line = _speed_violation_line_for_slot(1 if field_id == "p1_reasons" else 2)
            if speed_line and not any(_reason_line_is_speed_excess(t) for t in texts):
                texts.append(speed_line)
                texts = _dedupe_liability_lines(texts)
        li = []
        for i, tx in enumerate(texts):
            letter = letter_marks[i] if i < len(letter_marks) else str(i + 1)
            li.append(
                f"<li class='liability-reason'><strong>{html.escape(letter)}.</strong> "
                f"{html.escape(tx)}</li>"
            )
        return f"<ul class='liability-reasons'>{''.join(li)}</ul>" if li else ""

    def _owner_solidarity_html(party_idx: int, unlic: bool) -> str:
        text = _insurance_owner_solidarity_text(int(party_idx or 0), unqualified=bool(unlic))
        if not text:
            return ""
        return (
            "<div class='liability-owner-solidarity' style='margin-top:10px;font-size:13.5px;line-height:1.9;'>"
            f"{html.escape(text)}"
            "</div>"
        )

    def _conv(ord_label, ts, ratio, unlic, reasons_text: str = "", party_idx: int = 1):
        """طرف مدان بنسبة >0: أولاً/ثانياً ثم بنود من حقل الأسباب."""
        field_id = "p1_reasons" if int(party_idx) == 1 else "p2_reasons"
        try:
            _slot_rows = _party_rows_for_liability(st.session_state.get("parties") or [])
            _slot_party = _slot_rows[int(party_idx) - 1] if int(party_idx) - 1 < len(_slot_rows) else None
        except Exception:
            _slot_party = None
        expired = _is_expired_license_driver(_slot_party)
        slot_veh = _vehicle_for_liability_slot(party_idx)
        include_owner_ins = (
            int(ratio or 0) > 0
            and _vehicle_is_uninsured(slot_veh)
            and _vehicle_driver_is_owner(slot_veh)
        )
        ul = _conviction_lis(
            reasons_text,
            unlic,
            field_id=field_id,
            allow_article_fallback=int(ratio or 0) > 0,
            expired=expired and int(ratio or 0) > 0,
            include_owner_insurance=include_owner_ins,
        )
        deceased_note = ""
        if _party_is_deceased(ts, party_idx):
            deceased_note = (
                "<div class='liability-admin-note liability-deceased-note'>"
                f"{html.escape(EXPIRED_LICENSE_DECEASED_LINE)}"
                "</div>"
            )
        solidarity = _owner_solidarity_html(party_idx, unlic)
        ordinal = ord_label
        pct = int(ratio or 0)
        party_info = html.unescape(str(ts or ""))
        if int(pct) > 0:
            party_first_line = (
                f"{ordinal}: تقع مسؤولية الحادث على {party_info} بنسبة ({pct}%)؛ "
                f"وذلك للمخالفات النظامية الآتية:"
            )
        else:
            party_first_line = (
                f"{ordinal}: لا تقع مسؤولية في الحادث على {party_info} (بنسبة 0%)، "
                f"وتُخلى مسؤوليته من الحادث لعدم ثبوت خطأ أو إهمال من جانبه."
            )
        return (
            "<div class='liability-block'>"
            f"<div class='liability-heading'>{html.escape(party_first_line)}</div>"
            f"{ul}{deceased_note}{solidarity}</div>"
        )

    def _inn(ord_label, ts, unlic, reasons_text: str = "", party_idx: int = 1):
        """طرف بريء 0%: إعفاء (60)/(60/2) دون بنود إدانة قديمة + مخالفات إدارية مستقلة / سقوط (79/2)."""
        adm_bits = []
        try:
            admin_lines = _admin_violation_lines_for_zero_ratio(
                html.unescape(str(ts)),
                reasons_text or "",
                selected_ids=st.session_state.get("selected_articles") or [],
                party_index=party_idx,
            )
        except Exception:
            admin_lines = []
        if not admin_lines and _party_is_deceased(ts, party_idx):
            admin_lines = [
                f"• بالنسبة لـ({ts}): تسقط المخالفات المرورية الإدارية بوفاة المخالف بموجب المادة (79/2) من نظام المرور، "
                "مع بقاء المسؤولية في الحقوق الخاصة وفق الوجه الشرعي والنظامي."
            ]
        elif not admin_lines and unlic and not _party_is_deceased(ts, party_idx):
            admin_lines = [
                f"• ثبتت مخالفة إدارية مستقلة على ({ts}) بقيادة المركبة قبل الحصول على رخصة القيادة اللازمة "
                f"وفق المادة (32) من نظام المرور والفقرة (11) من جدول المخالفات رقم (5) الملحق به، "
                "وهي مخالفة إدارية مستقلة لا علاقة سببية لها بوقوع الحادث وفق الفقرة (60/1) من اللائحة التنفيذية، "
                "ولا تؤثر على إعفائه من مسؤولية الحادث (0%)."
            ]
        for line in admin_lines:
            clean = re.sub(r"^[-•*]+\s*", "", str(line or "").strip())
            if not clean:
                continue
            adm_bits.append(
                f"<div class='liability-innocent liability-admin-note'>{html.escape(clean)}</div>"
            )
        adm = "".join(adm_bits)
        solidarity = _owner_solidarity_html(party_idx, unlic)
        ordinal = ord_label
        pct = 0
        party_info = html.unescape(str(ts or ""))
        if int(pct) > 0:
            party_first_line = (
                f"{ordinal}: تقع مسؤولية الحادث على {party_info} بنسبة ({pct}%)؛ "
                f"وذلك للمخالفات النظامية الآتية:"
            )
        else:
            party_first_line = (
                f"{ordinal}: لا تقع مسؤولية في الحادث على {party_info} (بنسبة 0%)، "
                f"وتُخلى مسؤوليته من الحادث لعدم ثبوت خطأ أو إهمال من جانبه."
            )
        return (
            "<div class='liability-block liability-innocent-wrap'>"
            f"<div class='liability-heading liability-innocent'>{html.escape(party_first_line)}</div>"
            f"{adm}{solidarity}</div>"
        )

    u1, u2 = _unlic(1, p1_title), _unlic(2, p2_title)
    _p_src = st.session_state.get("parties")
    if isinstance(_p_src, list):
        _actual_party_rows = [r for r in _p_src if isinstance(r, dict)]
    elif hasattr(_p_src, "to_dict"):
        try:
            _actual_party_rows = [r for r in _p_src.to_dict("records") if isinstance(r, dict)]
        except Exception:
            _actual_party_rows = []
    else:
        _actual_party_rows = []
    _actual_party_count = _registered_liability_driver_count(_actual_party_rows)
    _solo_single_party = _actual_party_count <= 1
    intro_text = (
        "بعد المعاينة واستكمال إجراءات الاستدلال، واستناداً إلى المادة (60) من نظام المرور "
        "والفقرة (60/2) من لائحته التنفيذية، تتحدد مسؤولية الحادث على النحو الآتي:"
    )
    preamble = (
        "<div class='liability-heading liability-preamble'>"
        f"{html.escape(intro_text)}"
        "</div>"
    )
    party_blocks = []
    if p1_ratio > 0:
        party_blocks.append(_conv(party_ords[0], safe_p1_title, p1_ratio, u1, reasons_text=p1_reasons, party_idx=1))
    else:
        party_blocks.append(_inn(party_ords[0], safe_p1_title, u1, reasons_text=p1_reasons, party_idx=1))
    if not _solo_single_party:
        if p2_ratio > 0:
            party_blocks.append(_conv(party_ords[1], safe_p2_title, p2_ratio, u2, reasons_text=p2_reasons, party_idx=2))
        else:
            party_blocks.append(_inn(party_ords[1], safe_p2_title, u2, reasons_text=p2_reasons, party_idx=2))

    joined_parties = party_blocks[0] if party_blocks else ""
    if len(party_blocks) > 1:
        joined_parties = (
            party_blocks[0]
            + "<hr class='liability-divider' />"
            + "".join(party_blocks[1:])
        )
    inner_content = preamble + joined_parties + _taaddi_closing_html()
    return (
        '<div class="a4-keep-together liability-section">'
        f'<div class="section-badge">الرأي والمسؤولية</div>'
        f'<div class="box-content liability-box autofit-box section-box content-box report-box" data-autofit="liability">{inner_content}</div>'
        '</div>'
    )




_LIABILITY_RATIO_SINGLE_100 = "طرف واحد مستقل - الطرف الأول (100%)"
_LIABILITY_RATIO_SINGLE_0 = "طرف واحد مستقل - الطرف الأول (0%)"
_LIABILITY_RATIO_LOOKUP = {"100% الطرف الأول | 0% الطرف الثاني": (100, 0), "75% الطرف الأول | 25% الطرف الثاني": (75, 25), "50% الطرف الأول | 50% الطرف الثاني": (50, 50), "25% الطرف الأول | 75% الطرف الثاني": (25, 75), "0% الطرف الأول | 100% الطرف الثاني": (0, 100), _LIABILITY_RATIO_SINGLE_100: (100, 0), _LIABILITY_RATIO_SINGLE_0: (0, 0)}


def _liability_ratio_options_for_current_case():
    if _is_single_independent_liability_case():
        return [_LIABILITY_RATIO_SINGLE_100, _LIABILITY_RATIO_SINGLE_0]
    return [key for key in _LIABILITY_RATIO_LOOKUP.keys() if key not in (_LIABILITY_RATIO_SINGLE_100, _LIABILITY_RATIO_SINGLE_0)]


def _default_liability_ratio_for_current_case() -> str:
    if _is_single_independent_liability_case():
        return _LIABILITY_RATIO_SINGLE_100
    return "100% الطرف الأول | 0% الطرف الثاني"


def _coerce_liability_ratio_for_current_case(selected: str) -> str:
    value = str(selected or "").strip()
    options = _liability_ratio_options_for_current_case()
    if value in options:
        return value
    if _is_single_independent_liability_case():
        p1, _p2 = _LIABILITY_RATIO_LOOKUP.get(value, (100, 0))
        return _LIABILITY_RATIO_SINGLE_0 if int(p1 or 0) == 0 else _LIABILITY_RATIO_SINGLE_100
    if value == _LIABILITY_RATIO_SINGLE_0:
        return "100% الطرف الأول | 0% الطرف الثاني"
    if value == _LIABILITY_RATIO_SINGLE_100:
        return "100% الطرف الأول | 0% الطرف الثاني"
    return _default_liability_ratio_for_current_case()


def _persist_liability_ratio_selection(selected: str, *, mark_manual: bool | None = True) -> None:
    """احفظ نسبة المسؤولية في متغير دائم محمي لا يُفقد عند التنقل بين التبويبات."""
    opts = list(_LIABILITY_RATIO_LOOKUP.keys())
    value = _coerce_liability_ratio_for_current_case(selected)
    if value not in opts:
        value = _default_liability_ratio_for_current_case()
    st.session_state[SAVED_LIABILITY_RATIO_SELECT] = value
    # لا تكتب مفتاح الودجت إن كان موجوداً بنفس القيمة — تجنّب تعارض Streamlit
    if st.session_state.get("liability_ratio_select") != value:
        try:
            st.session_state["liability_ratio_select"] = value
        except Exception:
            pass
    p1, p2 = _LIABILITY_RATIO_LOOKUP.get(value, (100, 0))
    st.session_state["p1_ratio"] = int(p1)
    st.session_state["p2_ratio"] = int(p2)
    if mark_manual is True:
        st.session_state[LIABILITY_RATIO_IS_MANUAL] = True
    elif mark_manual is False:
        st.session_state[LIABILITY_RATIO_IS_MANUAL] = False
    st.session_state["_persisted_liability_ratio"] = value
    try:
        sync_permanent_form_data(reason="liability_ratio")
    except Exception:
        pass


def _on_liability_ratio_select_change() -> None:
    """أي اختيار يدوي من القائمة يثبّت النسبة ويمنع المحركات التلقائية من تغييرها."""
    selected = str(st.session_state.get("liability_ratio_select") or "")
    _persist_liability_ratio_selection(selected, mark_manual=True)


def _ensure_liability_ratio_defaults() -> None:
    opts = _liability_ratio_options_for_current_case()
    saved = str(st.session_state.get(SAVED_LIABILITY_RATIO_SELECT) or "").strip()
    current = str(st.session_state.get("liability_ratio_select") or "").strip()
    if saved in opts or saved in _LIABILITY_RATIO_LOOKUP:
        chosen = _coerce_liability_ratio_for_current_case(saved)
        st.session_state["liability_ratio_select"] = chosen
        st.session_state[SAVED_LIABILITY_RATIO_SELECT] = chosen
    elif current in opts or current in _LIABILITY_RATIO_LOOKUP:
        chosen = _coerce_liability_ratio_for_current_case(current)
        st.session_state["liability_ratio_select"] = chosen
        st.session_state[SAVED_LIABILITY_RATIO_SELECT] = chosen
    else:
        default = _default_liability_ratio_for_current_case()
        st.session_state["liability_ratio_select"] = default
        st.session_state[SAVED_LIABILITY_RATIO_SELECT] = default
    if LIABILITY_RATIO_IS_MANUAL not in st.session_state:
        st.session_state[LIABILITY_RATIO_IS_MANUAL] = False
    value = _coerce_liability_ratio_for_current_case(str(st.session_state.get("liability_ratio_select") or opts[0]))
    st.session_state["liability_ratio_select"] = value
    st.session_state[SAVED_LIABILITY_RATIO_SELECT] = value
    p1, p2 = _LIABILITY_RATIO_LOOKUP.get(value, (100, 0))
    st.session_state["p1_ratio"] = int(p1)
    st.session_state["p2_ratio"] = int(p2)


def restore_liability_ratio_automatic() -> None:
    """استعادة تلقائية صريحة لنسبة المسؤولية (زر استعادة / حادث جديد)."""
    st.session_state[LIABILITY_RATIO_IS_MANUAL] = False
    st.session_state[LIABILITY_RATIO_RESTORE_FLAG] = True
    default = _default_liability_ratio_for_current_case()
    _persist_liability_ratio_selection(default, mark_manual=False)


def resolve_liability_ratios_from_session(*, update_widget_state: bool = True):
    """قراءة نسب المسؤولية وصفات الأطراف من session مع fallback للظل.

    عند update_widget_state=False لا تُكتب مفاتيح ودجات (مثل liability_ratio_select)
    لأن الاستدعاء قد يأتي من بناء A4 بعد رسم الحقول.
    """
    selected = str(
        st.session_state.get(SAVED_LIABILITY_RATIO_SELECT)
        or get_form_value("liability_ratio_select")
        or "100% الطرف الأول | 0% الطرف الثاني"
    )
    # نسب الفقرة (60/2) فقط: 100 و75 و50 و25 و0 دون قيم وسيطة
    if selected not in _LIABILITY_RATIO_LOOKUP:
        selected = _default_liability_ratio_for_current_case()
        if update_widget_state and not st.session_state.get(LIABILITY_RATIO_IS_MANUAL):
            st.session_state.liability_ratio_select = selected
            st.session_state[SAVED_LIABILITY_RATIO_SELECT] = selected
    else:
        selected = _coerce_liability_ratio_for_current_case(selected)
        if update_widget_state:
            # لا تُعدّل اختيار المستخدم اليدوي؛ فقط زامن المحفوظ
            st.session_state[SAVED_LIABILITY_RATIO_SELECT] = selected
    p1_ratio, p2_ratio = _LIABILITY_RATIO_LOOKUP.get(selected, (100, 0))
    p1_title = str(
        get_form_value("p1_title_input")
        or st.session_state.get("party_role_title_1")
        or "قائد المركبة الأولى"
    )
    p2_role = str(get_form_value("p2_role_select") or "قائد المركبة الثانية")
    if p2_role == "تحديد صفة مخصصة":
        p2_title = str(get_form_value("p2_custom_title") or p2_role)
    else:
        p2_title = p2_role or str(st.session_state.get("party_role_title_2") or "قائد المركبة الثانية")
    p1_reasons = str(get_form_value("p1_reasons") or "")
    p2_reasons = str(get_form_value("p2_reasons") or "")
    # نسب/عنوان مشتقّة — ليست مفاتيح ودجات Streamlit
    st.session_state["p1_ratio"] = int(p1_ratio)
    st.session_state["p2_ratio"] = int(p2_ratio)
    st.session_state["p2_title"] = p2_title
    return p1_title, int(p1_ratio), p1_reasons, p2_title, int(p2_ratio), p2_reasons

def build_liability_html_from_session(*, update_widget_state: bool = True) -> str:
    try:
        sync_liability_reasons_to_selected_articles(st.session_state.get("selected_articles") or [])
    except Exception:
        pass
    try:
        _sync_expired_license_reasons()
    except Exception:
        pass
    try:
        _sync_speed_violation_reasons()
    except Exception:
        pass
    try:
        _sync_insurance_8c_reasons()
    except Exception:
        pass
    p1_title, p1_ratio, p1_reasons, p2_title, p2_ratio, p2_reasons = resolve_liability_ratios_from_session(
        update_widget_state=update_widget_state,
    )
    html_out = build_liability_section_html(
        p1_title=p1_title,
        p1_ratio=p1_ratio,
        p1_reasons=p1_reasons,
        p2_title=p2_title,
        p2_ratio=p2_ratio,
        p2_reasons=p2_reasons,
    )
    html_out = _refresh_saved_opinion_text(html_out)
    return html_out

def _tab3_print_text(field_id: str, shadow_key: str) -> str:
    """نص الطباعة: المسح الصريح يبقى فارغاً، والقفل اليدوي يُطبع كما حُفظ، والفراغ الأولي لا يُعتمد."""
    if _tab3_text_is_cleared(field_id):
        return ""
    _lock_key, _cleared_key, text_key = _tab3_guard_keys(field_id)
    if _tab3_text_is_locked(field_id):
        return str(
            st.session_state.get(text_key)
            or st.session_state.get(shadow_key)
            or _read_tab3_saved_text(field_id)
            or ""
        )
    saved = str(_read_tab3_saved_text(field_id) or "")
    if saved.strip():
        return saved
    shadow = str(st.session_state.get(shadow_key) or "")
    if shadow.strip():
        return shadow
    return str(get_form_value(field_id, "") or "")


def _accident_results_for_print() -> str:
    """إن كانت النتائج فارغة ولم تُمسح عمداً، ولّدها من الأطراف والمركبات قبل الطباعة."""
    if _tab3_text_is_cleared("accident_results"):
        return ""
    if _tab3_text_is_locked("accident_results"):
        return str(
            st.session_state.get("_persisted_results_text")
            or _read_tab3_saved_text("accident_results")
            or ""
        )
    current = _strip_results_lead_in(_read_tab3_saved_text("accident_results"))
    if str(current or "").strip():
        return current
    generated = _strip_results_lead_in(build_accident_results_text())
    if generated:
        _write_tab3_saved_text("accident_results", generated, mark_manual=False)
    return generated


def load_a4_report_fields_from_session(*, update_widget_state: bool = False) -> dict:
    """تهيئة كل حقول تقرير A4 من session مع fallback لظل _PERMANENT_FORM_DATA_.

    افتراضياً update_widget_state=False لأن البناء يحدث بعد رسم حقول الأطراف/المسؤولية.
    لا يُعاد حقن مفاتيح الودجات هنا — get_form_value يقرأ من الظل مباشرة.
    """
    # لا تستدعِ reinject_permanent_form_data هنا: قد يكتب مفاتيح ودجات بعد إنشائها.
    # التصنيف والحقوق ونص الإجراءات تُقرأ من مفاتيح الظل الدائمة أولاً.
    accident_nature = str(
        st.session_state.get(PERSISTED_ACCIDENT_CLASSIFICATION)
        or get_form_value("accident_nature")
        or get_form_value("acc_nature_sel")
        or get_form_value("acc_nature_custom")
        or ""
    )
    if accident_nature == "تحديد تصنيف مخصص":
        accident_nature = str(get_form_value("acc_nature_custom") or st.session_state.get(PERSISTED_ACCIDENT_CLASSIFICATION) or "")
    rights_status = str(
        st.session_state.get(PERSISTED_RIGHTS_STATUS)
        or get_form_value("rights_status")
        or get_form_value("rights_sel")
        or get_form_value("rights_custom")
        or ""
    )
    if rights_status == RIGHTS_CUSTOM_OPTION:
        rights_status = str(get_form_value("rights_custom") or st.session_state.get(PERSISTED_RIGHTS_STATUS) or "")
    persisted_actions = st.session_state.get(PERSISTED_ACTIONS_FINAL_TEXT)
    if st.session_state.get(PERSISTED_ACTIONS_LOCKED) and persisted_actions is not None:
        actions_raw = str(persisted_actions)
        st.session_state[ACTIONS_FINAL_TEXT] = actions_raw
        st.session_state[SAVED_PROCEDURES_TEXT] = actions_raw
    else:
        try:
            _sync_actions_widget_into_final(lock_if_changed=True)
        except Exception:
            pass
        actions_raw = str(
            persisted_actions
            or get_form_value(ACTIONS_FINAL_TEXT)
            or get_form_value(SAVED_PROCEDURES_TEXT)
            or get_form_value(ACTIONS_TEXTAREA_WIDGET)
            or get_form_value("actions_taken_editor")
            or ""
        )
    final_actions_html = build_final_actions_html(actions_raw)
    fields = {
        "acc_num": _read_core_accident_value("p1_acc_number"),
        "acc_date": st.session_state.get("hijri_date") or st.session_state.get("p1_acc_date", ""),
        "acc_time": st.session_state.get("p1_acc_time", ""),
        "acc_loc": _read_core_accident_value("p1_acc_location"),
        "acc_type": st.session_state.get("p1_acc_type_choice") or st.session_state.get("p1_acc_type", ""),
        "acc_injuries": st.session_state.get("p1_acc_injuries", 0),
        "acc_deaths": st.session_state.get("p1_acc_deaths", 0),
        "acc_weather": st.session_state.get("p1_acc_weather_choice") or st.session_state.get("p1_acc_weather", ""),
        "acc_cause": _read_core_accident_value("p1_acc_cause"),
        "acc_results": _accident_results_for_print(),
        "acc_how": _tab3_print_text("technical_description", PERSISTED_TECHNICAL_DESCRIPTION),
        "accident_nature": accident_nature,
        "accident_nature_val": accident_nature,
        "rights_status": rights_status,
        "rights_status_val": rights_status,
        "participating_agency": get_form_value("criminal_participating_agency", ""),
        "escaped_vehicles": get_form_value("criminal_escaped_vehicles", ""),
        "shots_fired": get_form_value("criminal_shots_fired", ""),
        "contraband_found": get_form_value("criminal_contraband_found", ""),
        "road_name_sign": st.session_state.get("sketch_road_name", ""),
        "legend_keys": [str(st.session_state.get(f"legend_key_{index}") or "") for index in range(1, 11)],
        "final_actions_html": final_actions_html or str(get_form_value("final_actions_html") or ""),
        "parties_df": pd.DataFrame(st.session_state.get("parties") or []),
        "vehicles_df": pd.DataFrame(
            _filter_report_vehicle_records(
                st.session_state.get("parties") or [],
                st.session_state.get("vehicles") or [],
            )
        ),
        "liability_html": build_liability_html_from_session(update_widget_state=update_widget_state)
        or get_form_value(SAVED_OPINION_TEXT)
        or get_form_value("liability_html")
        or "",
    }
    # مزامنة قيم مشتقة غير مرتبطة بودجات (ليست مفاتيح text_input/selectbox)
    st.session_state["accident_nature"] = accident_nature
    st.session_state["rights_status"] = rights_status
    return fields

def _signature_box(sig_base64):
    image_html = ""
    if str(sig_base64 or "").startswith("data:image/"):
        image_html = (
            f'<img src="{sig_base64}" style="max-height: 64px; width: auto; max-width: 100%; object-fit: contain; display: block; margin: 2px auto;" '
            "onerror=\"this.style.display='none'\">"
        )
    return (
        '<div style="margin: 0; padding: 0; line-height: 1.15;">'
        '<span style="font-weight: bold;">التوقيع:</span><br>'
        f"{image_html}"
        '<div style="border-bottom: 1px solid #111; height: 12px; margin: 1px 8px 0;"></div>'
        "</div>"
    )

def _parse_model_json(text):
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        cleaned = cleaned.rsplit("```", 1)[0]
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        cleaned = cleaned[start:end + 1]
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data

def _groq_vision(api_key, image_paths):
    import urllib.request
    prompt = (
        "أنت خبير تحقيق حوادث مرورية في الأمن العام السعودي. "
        "حلّل صور الحادث وأعد JSON فقط دون شرح. "
        "scenario يجب أن تكون واحدة من هذه القيم حرفياً: "
        "تجاوز واصطدام أمامي بزاوية | استدارة يوتيرن واصطدام جانبي | تصادم خلفي | تصادم تقاطع | "
        "انحراف واصطدام بجسم ثابت | انقلاب | دهس. "
        "road_type واحد من: مزدوج بجزيرة وسطية | مفرد مسارين | تقاطع | جبلي. "
        "lane_direction: يمين أو يسار لمسار الطرف الأول. "
        "vehicle1_type و vehicle1_color و vehicle2_type و vehicle2_color والألوان بصيغة #hex. "
        "collision_angle رقم من 20 إلى 70، و skid_length رقم من 40 إلى 220. "
        "how_it_happened صياغة عربية رسمية لكيفية الوقوع. "
        "keys أربع عبارات عربية لمفاتيح الكروكي. "
        "date_text و coordinates_text هما نص ختم الكاميرا أسفل الصورة (التاريخ والإحداثيات)، "
        "و camera_timestamp النص الكامل لذلك الختم، واتركها فارغة إن لم تُقرأ."
    )
    parts = [{"type": "text", "text": prompt}]
    for path in image_paths:
        image = Image.open(path)
        image.thumbnail((1280, 1280))
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, format="JPEG", quality=85)
        encoded = base64.b64encode(buffer.getvalue()).decode()
        parts.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{encoded}"},
        })
    last_error = None
    for model in GROQ_VISION_MODELS:
        payload = json.dumps({
            "model": model,
            "temperature": 0.2,
            "messages": [{"role": "user", "content": parts}],
        }).encode()
        request = urllib.request.Request(
            "https://api.groq.com/openai/v1/chat/completions",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                body = json.loads(response.read().decode())
            content = body["choices"][0]["message"]["content"]
            return _parse_model_json(content)
        except Exception:
            last_error = "vision"
            continue
    raise RuntimeError(last_error or "vision")

def _lerp(a, b, t):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)

def _badge(draw, xy, number, font):
    draw.ellipse([xy[0], xy[1], xy[0] + 30, xy[1] + 30], fill="white", outline="#9b2226", width=3)
    draw.text((xy[0] + 9, xy[1] + 4), str(number), fill="#9b2226", font=font)

SKETCH_SCENARIOS = (
    "تجاوز واصطدام أمامي بزاوية",
    "استدارة يوتيرن واصطدام جانبي",
    "تصادم خلفي",
    "تصادم تقاطع",
    "انحراف واصطدام بجسم ثابت",
    "انقلاب",
    "دهس",
)
_COLOR_NAMES = {
    "أبيض": "#ffffff", "white": "#ffffff",
    "زيتوني": "#556b2f", "olive": "#556b2f",
    "أسود": "#222222", "اسود": "#222222", "black": "#222222",
    "أحمر": "#c1121f", "احمر": "#c1121f", "red": "#c1121f",
    "أزرق": "#1d4e89", "ازرق": "#1d4e89", "blue": "#1d4e89",
    "فضي": "#adb5bd", "رمادي": "#6c757d", "silver": "#adb5bd", "gray": "#6c757d",
    "أخضر": "#2d6a4f", "اخضر": "#2d6a4f", "green": "#2d6a4f",
    "بيج": "#d4a373", "بني": "#6f4e37", "برتقالي": "#e76f51", "أصفر": "#ffd60a", "اصفر": "#ffd60a",
}

def _match_scenario(value):
    text = str(value or "").strip()
    for name in SKETCH_SCENARIOS:
        if text == name or name in text or text in name:
            return name
    hints = (
        ("يوتيرن", SKETCH_SCENARIOS[1]),
        ("جانبي", SKETCH_SCENARIOS[1]),
        ("خلفي", SKETCH_SCENARIOS[2]),
        ("تقاطع", SKETCH_SCENARIOS[3]),
        ("جسم", SKETCH_SCENARIOS[4]),
        ("انحراف", SKETCH_SCENARIOS[4]),
        ("انقلاب", SKETCH_SCENARIOS[5]),
        ("دهس", SKETCH_SCENARIOS[6]),
        ("أمامي", SKETCH_SCENARIOS[0]),
        ("تجاوز", SKETCH_SCENARIOS[0]),
    )
    for hint, name in hints:
        if hint in text:
            return name
    return None

def _paint(color, fallback):
    text = str(color or "").strip()
    if text.startswith("#") and len(text) in (4, 7):
        return text
    return _COLOR_NAMES.get(text, fallback)

def _text_fill(color):
    raw = str(color or "").lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    try:
        red, green, blue = int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    except (ValueError, IndexError):
        return "white"
    return "#111111" if (red * 0.3 + green * 0.59 + blue * 0.11) > 165 else "white"

def _lane_is_left(lane_direction):
    text = str(lane_direction or "")
    return "يسر" in text or text.lower() in {"left", "l"}

def _clamp_number(value, low, high, fallback):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, number))

def _vehicle_field(data, index, field, fallback):
    direct = data.get(f"vehicle{index}_{field}") or data.get(f"car{index}_{field}")
    if direct:
        return str(direct)
    vehicles = data.get("vehicles") or []
    if index - 1 < len(vehicles) and isinstance(vehicles[index - 1], dict):
        item = vehicles[index - 1]
        if field == "type":
            return str(item.get("type") or item.get("name") or fallback)
        return str(item.get("color") or fallback)
    return fallback

def _store_analysis(data, road_name):
    st.session_state.ai_sketch = data
    scenario = _match_scenario(data.get("scenario") or data.get("collision_type"))
    if scenario:
        st.session_state.sketch_scenario = scenario
    if data.get("road_type"):
        st.session_state.sketch_road_type = str(data.get("road_type"))
    lane = str(data.get("lane_direction") or data.get("lane") or "")
    if "يسر" in lane or lane.lower() == "left":
        st.session_state.sketch_lane = "يسار"
    elif "يمن" in lane or lane.lower() == "right":
        st.session_state.sketch_lane = "يمين"
    st.session_state.sketch_v1_type = _vehicle_field(data, 1, "type", st.session_state.get("sketch_v1_type", "نيسان باترول"))
    st.session_state.sketch_v1_color = _paint(
        _vehicle_field(data, 1, "color", st.session_state.get("sketch_v1_color", "#556b2f")),
        "#556b2f",
    )
    st.session_state.sketch_v2_type = _vehicle_field(data, 2, "type", st.session_state.get("sketch_v2_type", "تويوتا هايلكس"))
    st.session_state.sketch_v2_color = _paint(
        _vehicle_field(data, 2, "color", st.session_state.get("sketch_v2_color", "#ffffff")),
        "#ffffff",
    )
    if data.get("collision_angle") is not None:
        st.session_state.collision_angle = int(_clamp_number(data.get("collision_angle"), 20, 70, 45))
    if data.get("skid_length") is not None:
        st.session_state.sketch_skid_length = int(_clamp_number(data.get("skid_length"), 40, 220, 140))
    st.session_state.sketch_swapped = False
    keys = data.get("keys") if isinstance(data.get("keys"), list) else []
    lane_label = st.session_state.get("sketch_lane", "يسار")
    fallbacks = [
        f"1 - {data.get('road_type') or road_name}",
        f"2 - {st.session_state.sketch_v1_type} في المسار {lane_label}",
        f"3 - {scenario or data.get('collision_point') or 'نقطة الاصطدام'}",
        "4 - آثار الكبح والفرامل",
    ]
    for index in range(4):
        text = str(keys[index]).strip() if index < len(keys) and str(keys[index]).strip() else fallbacks[index]
        if not text.startswith(f"{index + 1}"):
            text = f"{index + 1} - {text}"
        st.session_state[f"legend_key_{index + 1}"] = text
    how = str(data.get("how_it_happened") or "").strip()
    date_text = str(data.get("date_text") or "").strip()
    coordinates = str(data.get("coordinates_text") or "").strip()
    timestamp = str(data.get("camera_timestamp") or "").strip()
    if not date_text and timestamp:
        date_text = timestamp
    extras = []
    if date_text:
        extras.append(f"التاريخ المقروء أسفل الصورة: {date_text}")
        st.session_state.acc_date_override = date_text
    if coordinates:
        extras.append(f"الإحداثيات المقروءة أسفل الصورة: {coordinates}")
        st.session_state.acc_loc_override = coordinates
    articles = data.get("traffic_law_articles") or []
    if articles:
        extras.append("مواد نظام المرور: " + "، ".join(str(item) for item in articles))
    narrative = "\n".join(part for part in [how, *extras] if part)
    if narrative:
        st.session_state.acc_how_override = narrative

def _car_sprite(label, color, kind_name):
    text = str(kind_name or "")
    pickup = any(word in text for word in ("هايل", "وانيت", "غمار", "بيك", "داتسن"))
    suv = any(word in text for word in ("باترول", "رباعي", "جيب"))
    sprite = Image.new("RGBA", (96, 158), (0, 0, 0, 0))
    pen = ImageDraw.Draw(sprite)
    pen.rounded_rectangle([18, 8, 78, 148], radius=12, fill=color, outline="#222222", width=2)
    pen.polygon([(26, 16), (70, 16), (64, 42), (32, 42)], fill="#d7ecf5", outline="#243028")
    if pickup:
        pen.rectangle([24, 102, 72, 140], fill="#d7ecf5", outline="#333333")
        if "هايل" in text:
            pen.rectangle([18, 48, 26, 140], fill="#d00000")
            pen.rectangle([70, 48, 78, 140], fill="#d00000")
    if suv:
        pen.ellipse([36, 116, 60, 142], fill="#111111")
    for tire in ((2, 24), (78, 24), (2, 108), (78, 108)):
        pen.rounded_rectangle([tire[0], tire[1], tire[0] + 16, tire[1] + 30], radius=3, fill="#111111")
    pen.text((22, 62), str(label)[:8], fill=_text_fill(color), font=_arabic_font(14))
    return sprite

def _rolled_sprite(label, color):
    sprite = Image.new("RGBA", (176, 84), (0, 0, 0, 0))
    pen = ImageDraw.Draw(sprite)
    pen.rounded_rectangle([8, 34, 166, 76], radius=12, fill=color, outline="#222222", width=2)
    for x in (22, 58, 100, 136):
        pen.ellipse([x, 6, x + 24, 30], fill="#111111", outline="#333333")
    pen.text((48, 46), str(label)[:8], fill=_text_fill(color), font=_arabic_font(14))
    return sprite

def _road_x(y, frac):
    t = min(1.0, max(0.0, (y - 36) / (830 - 36)))
    left = 250 + (130 - 250) * t
    right = 470 + (590 - 470) * t
    return left + (right - left) * frac

def _rotated_anchor(size, anchor, angle):
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    mark = ImageDraw.Draw(layer)
    x, y = anchor
    mark.ellipse([x - 3, y - 3, x + 3, y + 3], fill=(255, 0, 0, 255))
    turned = layer.rotate(angle, expand=True, resample=Image.Resampling.BICUBIC)
    width, height = turned.size
    total_x = total_y = count = 0
    for index, pixel in enumerate(turned.getdata()):
        if pixel[0] > 200 and pixel[3] > 120 and pixel[1] < 90:
            total_x += index % width
            total_y += index // width
            count += 1
    if not count:
        return turned.size, (width / 2, height / 2)
    return turned.size, (total_x / count, total_y / count)

def _place_front(base, sprite, front_xy, rotation):
    rotation = float(rotation or 0)
    anchor = (sprite.size[0] / 2, 14)
    if abs(rotation) < 0.1:
        base.paste(sprite, (int(front_xy[0] - anchor[0]), int(front_xy[1] - anchor[1])), sprite)
        return
    _, (ax, ay) = _rotated_anchor(sprite.size, anchor, rotation)
    turned = sprite.rotate(rotation, expand=True, resample=Image.Resampling.BICUBIC)
    base.paste(turned, (int(front_xy[0] - ax), int(front_xy[1] - ay)), turned)

def _impact(draw, x, y, radius=68):
    box = [x - radius, y - radius, x + radius, y + radius]
    for start in range(0, 360, 28):
        draw.arc(box, start, start + 16, fill="#d00000", width=4)
    for dx, dy, color in (
        (-16, 6, "#adb5bd"), (8, 14, "#f8f9fa"), (18, -4, "#4cc9f0"),
        (-6, 22, "#6c757d"), (16, 24, "#dee2e6"), (-22, 18, "#90e0ef"),
    ):
        draw.ellipse([x + dx, y + dy, x + dx + 8, y + dy + 8], fill=color, outline="#495057")

def _skid(draw, x, y, length, dx=0):
    end_y = min(820, y + length)
    draw.line([(x, y), (x + dx, end_y)], fill="#111111", width=5)
    draw.line([(x + 34, y), (x + 34 + dx, end_y)], fill="#111111", width=5)

def _compass(draw, font):
    draw.rectangle([600, 28, 690, 112], fill="white", outline="#1b4332", width=2)
    draw.polygon([(645, 36), (630, 68), (660, 68)], fill="#1b4332")
    draw.text((620, 74), "شمال", fill="#1b4332", font=font)

def _person(draw, x, y):
    draw.ellipse([x - 9, y - 30, x + 9, y - 12], fill="#f4a261", outline="#222222", width=2)
    draw.line([(x, y - 12), (x, y + 16)], fill="#222222", width=4)
    draw.line([(x - 14, y), (x + 14, y)], fill="#222222", width=4)
    draw.line([(x, y + 16), (x - 12, y + 38)], fill="#222222", width=4)
    draw.line([(x, y + 16), (x + 12, y + 38)], fill="#222222", width=4)

def _open_board(road_type):
    mountainous = "جبل" in str(road_type)
    img = Image.new("RGB", (720, 860), "#d8f3dc" if mountainous else "#e9ecef")
    draw = ImageDraw.Draw(img)
    if mountainous:
        draw.polygon([(0, 0), (210, 0), (150, 210), (0, 300)], fill="#1b4332")
        draw.polygon([(0, 180), (170, 250), (80, 520), (0, 600)], fill="#2d6a4f")
        draw.polygon([(0, 480), (150, 620), (40, 860), (0, 860)], fill="#40916c")
        draw.polygon([(720, 0), (500, 0), (560, 230), (720, 340)], fill="#1b4332")
        draw.polygon([(720, 200), (540, 280), (620, 560), (720, 640)], fill="#2d6a4f")
        draw.polygon([(720, 500), (560, 640), (680, 860), (720, 860)], fill="#40916c")
    else:
        draw.rectangle([0, 0, 720, 860], fill="#c7d0c3")
    return img, draw

def _straight_road(draw, road_type):
    draw.polygon([(250, 36), (470, 36), (590, 830), (130, 830)], fill="#3a3f45")
    left_top, left_bottom = (250, 36), (130, 830)
    right_top, right_bottom = (470, 36), (590, 830)
    draw.line([_lerp(left_top, left_bottom, 0.02), _lerp(left_top, left_bottom, 0.98)], fill="#ffd60a", width=5)
    draw.line([_lerp(right_top, right_bottom, 0.02), _lerp(right_top, right_bottom, 0.98)], fill="#ffd60a", width=5)
    median = "جزيرة" in str(road_type) or "مزدوج" in str(road_type)
    if median:
        island = [
            _lerp(left_top, right_top, 0.42), _lerp(left_top, right_top, 0.58),
            _lerp(left_bottom, right_bottom, 0.58), _lerp(left_bottom, right_bottom, 0.42),
        ]
        draw.polygon(island, fill="#2d6a4f")
        for frac in (0.40, 0.60):
            draw.line([_lerp(left_top, right_top, frac), _lerp(left_bottom, right_bottom, frac)], fill="white", width=4)
    else:
        for frac in (0.47, 0.53):
            draw.line([_lerp(left_top, right_top, frac), _lerp(left_bottom, right_bottom, frac)], fill="white", width=4)

def _cross_road(draw):
    draw.rectangle([210, 20, 510, 840], fill="#3a3f45")
    draw.rectangle([20, 330, 700, 530], fill="#3a3f45")
    draw.rectangle([214, 20, 228, 330], fill="#ffd60a")
    draw.rectangle([492, 20, 506, 330], fill="#ffd60a")
    draw.rectangle([214, 530, 228, 840], fill="#ffd60a")
    draw.rectangle([492, 530, 506, 840], fill="#ffd60a")
    draw.rectangle([20, 334, 210, 348], fill="#ffd60a")
    draw.rectangle([510, 334, 700, 348], fill="#ffd60a")
    draw.rectangle([20, 512, 210, 526], fill="#ffd60a")
    draw.rectangle([510, 512, 700, 526], fill="#ffd60a")
    for x in range(250, 470, 28):
        draw.line([(x, 40), (x + 14, 40)], fill="white", width=3)
        draw.line([(x, 820), (x + 14, 820)], fill="white", width=3)
    for y in range(360, 510, 28):
        draw.line([(40, y), (40, y + 14)], fill="white", width=3)
        draw.line([(680, y), (680, y + 14)], fill="white", width=3)

def _lane_x(y, left_lane, primary):
    if left_lane:
        frac = 0.27 if primary else 0.73
    else:
        frac = 0.73 if primary else 0.27
    return _road_x(y, frac)

def generate_ai_vision_sketch(
    scenario,
    road_type,
    lane_direction,
    vehicle1_type,
    vehicle1_color,
    vehicle2_type,
    vehicle2_color,
    collision_angle,
    skid_length,
):
    font = _arabic_font(18)
    name = _match_scenario(scenario) or SKETCH_SCENARIOS[0]
    angle = _clamp_number(collision_angle, 15, 80, 45)
    skid = _clamp_number(skid_length, 40, 220, 140)
    left_lane = _lane_is_left(lane_direction)
    color1 = _paint(vehicle1_color, "#556b2f")
    color2 = _paint(vehicle2_color, "#ffffff")
    car1 = _car_sprite(vehicle1_type, color1, vehicle1_type)
    car2 = _car_sprite(vehicle2_type, color2, vehicle2_type)
    img, draw = _open_board(road_type)
    if name == "تصادم تقاطع":
        _cross_road(draw)
        contact = (360, 430)
        _place_front(img, car1, (contact[0] - 70, contact[1] + 20), 0)
        side = -90 if left_lane else 90
        _place_front(img, car2, (contact[0] + (80 if left_lane else -80), contact[1]), side + (angle - 45) * 0.3)
        _skid(draw, contact[0] - 88, contact[1] + 150, skid, -8)
        _impact(draw, contact[0], contact[1])
        _badge(draw, (250, 80), 1, font)
        _badge(draw, (250, 620), 2, font)
        _badge(draw, (430, 360), 3, font)
        _badge(draw, (250, 740), 4, font)
    else:
        _straight_road(draw, road_type)
        if name == "استدارة يوتيرن واصطدام جانبي":
            contact_y = 470
            contact_x = _lane_x(contact_y, left_lane, True)
            turn = (70 + (angle - 45)) if left_lane else -(70 + (angle - 45))
            _place_front(img, car2, (contact_x, contact_y - 10), turn)
            _place_front(img, car1, (contact_x, contact_y + 78), 0)
            arc_box = [contact_x - 40, 180, contact_x + 220, 460] if left_lane else [contact_x - 220, 180, contact_x + 40, 460]
            draw.arc(arc_box, 200 if left_lane else 20, 330 if left_lane else 150, fill="#f4a261", width=5)
            _skid(draw, contact_x - 18, contact_y + 200, skid)
            _impact(draw, contact_x, contact_y + 20, 60)
            _badge(draw, (int(_road_x(100, 0.2)), 80), 1, font)
            _badge(draw, (int(contact_x - 70), contact_y + 120), 2, font)
            _badge(draw, (int(contact_x + 50), contact_y - 40), 3, font)
            _badge(draw, (int(contact_x - 20), min(790, contact_y + 200 + skid * 0.4)), 4, font)
        elif name == "تصادم خلفي":
            lane_x = _lane_x(420, left_lane, True)
            _place_front(img, car2, (lane_x, 300), 0)
            _place_front(img, car1, (lane_x, 470), (angle - 45) * 0.15)
            _skid(draw, lane_x - 18, 610, skid)
            _impact(draw, lane_x, 455, 48)
            _badge(draw, (int(_road_x(90, 0.18)), 70), 1, font)
            _badge(draw, (int(lane_x + 60), 330), 2, font)
            _badge(draw, (int(lane_x - 80), 430), 3, font)
            _badge(draw, (int(lane_x + 50), min(790, 640 + skid * 0.35)), 4, font)
        elif name == "انحراف واصطدام بجسم ثابت":
            contact_y = 430
            contact_x = _road_x(contact_y, 0.08 if left_lane else 0.92)
            barrier = (int(contact_x - 30), contact_y - 20)
            draw.rectangle([barrier[0], barrier[1], barrier[0] + 42, barrier[1] + 86], fill="#6c757d", outline="#222222", width=2)
            draw.line([(barrier[0] + 6, barrier[1] + 10), (barrier[0] + 36, barrier[1] + 74)], fill="#ffd60a", width=4)
            draw.line([(barrier[0] + 36, barrier[1] + 10), (barrier[0] + 6, barrier[1] + 74)], fill="#ffd60a", width=4)
            yaw = -angle if left_lane else angle
            _place_front(img, car1, (contact_x + (20 if left_lane else -20), contact_y + 30), yaw)
            other_x = _lane_x(260, left_lane, False)
            _place_front(img, car2, (other_x, 230), 180)
            _skid(draw, _lane_x(560, left_lane, True), 560, skid, -40 if left_lane else 40)
            _impact(draw, contact_x, contact_y + 10, 54)
            _badge(draw, (int(_road_x(90, 0.2)), 70), 1, font)
            _badge(draw, (int(other_x - 40), 250), 2, font)
            _badge(draw, (barrier[0] - 10, barrier[1] + 90), 3, font)
            _badge(draw, (int(_lane_x(700, left_lane, True)), 730), 4, font)
        elif name == "انقلاب":
            lane_x = _lane_x(480, left_lane, True)
            rolled = _rolled_sprite(vehicle1_type, color1)
            img.paste(rolled, (int(lane_x - 90), 390), rolled)
            other_x = _lane_x(300, left_lane, False)
            _place_front(img, car2, (other_x, 260), 180)
            _skid(draw, lane_x - 10, 500, skid, 20 if left_lane else -20)
            _impact(draw, lane_x, 430, 58)
            _badge(draw, (int(_road_x(90, 0.18)), 70), 1, font)
            _badge(draw, (int(other_x + 40), 280), 2, font)
            _badge(draw, (int(lane_x + 70), 400), 3, font)
            _badge(draw, (int(lane_x - 50), min(790, 560 + skid * 0.3)), 4, font)
        elif name == "دهس":
            lane_x = _lane_x(430, left_lane, True)
            zebra_y = 390
            x0 = _road_x(zebra_y, 0.08)
            x1 = _road_x(zebra_y, 0.92)
            step = x0
            while step < x1:
                draw.rectangle([step, zebra_y, step + 16, zebra_y + 46], fill="white")
                step += 30
            _person(draw, lane_x, zebra_y + 8)
            _place_front(img, car1, (lane_x, zebra_y + 70), 0)
            shoulder_x = _road_x(260, 0.04 if left_lane else 0.96)
            _place_front(img, car2, (shoulder_x, 240), 90 if left_lane else -90)
            _skid(draw, lane_x - 16, zebra_y + 200, skid)
            _impact(draw, lane_x, zebra_y + 16, 46)
            _badge(draw, (int(_road_x(90, 0.18)), 70), 1, font)
            _badge(draw, (int(lane_x + 56), zebra_y + 90), 2, font)
            _badge(draw, (int(lane_x - 70), zebra_y - 10), 3, font)
            _badge(draw, (int(lane_x + 40), min(790, zebra_y + 230 + skid * 0.25)), 4, font)
        else:
            contact_y = 450
            contact_x = _lane_x(contact_y, left_lane, True)
            _place_front(img, car1, (contact_x, contact_y), 0)
            yaw = -(180 - angle) if left_lane else (180 - angle)
            _place_front(img, car2, (contact_x, contact_y - 6), yaw)
            _skid(draw, contact_x - 18, contact_y + 150, skid)
            _impact(draw, contact_x, contact_y)
            _badge(draw, (int(_road_x(90, 0.18)), 70), 1, font)
            _badge(draw, (int(contact_x - 70), contact_y + 80), 2, font)
            _badge(draw, (int(contact_x + 46), contact_y - 36), 3, font)
            _badge(draw, (int(contact_x + 10), min(790, contact_y + 170 + skid * 0.25)), 4, font)
    _compass(draw, font)
    return img.convert("RGB")

_absorb_groq_env()
try:
    SAVED_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass
@st.cache_data(show_spinner=False)
def _find_bayyinah_logo():
    folder = str(Path(__file__).resolve().parent)
    for name in ("bayyinah_logo.jpg", "bayyinah_logo.png"):
        candidate = str(Path(folder) / name)
        if not os.path.isfile(candidate):
            continue
        try:
            with Image.open(candidate) as logo_image:
                logo_image.verify()
        except OSError:
            continue
        return candidate
    return ""

_bayyinah_logo_path = Path(_find_bayyinah_logo()) if _find_bayyinah_logo() else None

def _bayyinah_logo_ready():
    return _bayyinah_logo_path is not None

_ui_icon_path = Path(__file__).resolve().parent / "static" / "icon.ico"
if not _ui_icon_path.is_file():
    _ui_icon_path = Path(__file__).resolve().parent / "bayyinah_logo.jpg"
_page_icon = str(_ui_icon_path) if _ui_icon_path.is_file() else "🚨"
_BAYYINAH_APP_URL = "https://accident-kroky.streamlit.app/"
st.set_page_config(
    page_title="منظومة بينة الذكي للحوادث المرورية",
    page_icon=_page_icon,
    layout="wide",
    initial_sidebar_state="expanded"
)

# === MULTI_DEPT_AUTH_START ===
def _auth_secret_bytes() -> bytes:
    return str(_BAYYINAH_AUTH_SECRET).encode("utf-8")


def _b64url_encode(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def _b64url_decode(token: str) -> str:
    pad = "=" * (-len(token) % 4)
    return base64.urlsafe_b64decode((token + pad).encode("ascii")).decode("utf-8")


def make_auth_token(dept_id: str, cid: str, ttl_sec: int = 60 * 60 * 24 * 45) -> str:
    exp = int(time.time()) + int(ttl_sec)
    payload = f"{dept_id}|{cid}|{exp}"
    sig = hmac.new(_auth_secret_bytes(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return _b64url_encode(f"{payload}|{sig}")


def verify_auth_token(token: str, cid: str) -> str | None:
    """يعيد dept_id عند صحة التوقيع وتطابق cid وعدم انتهاء الصلاحية."""
    if not token or not cid:
        return None
    try:
        raw = _b64url_decode(str(token).strip())
        parts = raw.split("|")
        if len(parts) != 4:
            return None
        dept_id, token_cid, exp_s, sig = parts
        if token_cid != cid:
            return None
        if dept_id not in DEPARTMENTS_CONFIG:
            return None
        if int(exp_s) < int(time.time()):
            return None
        payload = f"{dept_id}|{token_cid}|{exp_s}"
        expect = hmac.new(_auth_secret_bytes(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expect, sig):
            return None
        return dept_id
    except Exception:
        return None


def ensure_browser_cid() -> str:
    try:
        qp_cid = str(st.query_params.get("cid") or "").strip()
    except Exception:
        qp_cid = ""
    # فضّل cid من الرابط لدعم F5 وعزل المسودات بين المتصفحات
    cid = str(qp_cid or st.session_state.get("browser_cid") or "").strip()
    if not cid or len(cid) < 8:
        cid = secrets.token_urlsafe(16)
    st.session_state["browser_cid"] = cid
    return cid


def configure_department_workspace(dept_id: str, cid: str) -> None:
    """يربط مسارات الحفظ/المسودات/الصور بالقسم النشط ومعرف المتصفح."""
    global SAVED_IMAGES_DIR, DRAFT_FILE_PATH, P1_AUTOSAVE_PATH, DEPT_STAFF_PATH
    global DEPT_STAFF_STORAGE_KEY, _PERMANENT_FORM_DISK, DEFAULT_DEPT_STAFF
    dept = str(dept_id or "ardah").strip() or "ardah"
    st.session_state["active_dept_id"] = dept
    st.session_state["browser_cid"] = cid
    st.session_state["_auth_verified_ok"] = True
    SAVED_IMAGES_DIR = _select_images_dir(dept)
    try:
        SAVED_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    DRAFT_FILE_PATH = get_draft_file_path(dept, cid, for_write=True)
    P1_AUTOSAVE_PATH = get_p1_autosave_path(dept, cid, for_write=True)
    DEPT_STAFF_PATH = get_dept_staff_path(dept)
    DEPT_STAFF_STORAGE_KEY = get_dept_staff_storage_key(dept)
    _PERMANENT_FORM_DISK = get_permanent_form_disk(dept)
    DEFAULT_DEPT_STAFF = default_dept_staff_for(dept)
    try:
        import bayyinah_persistence as _bp_cfg
        _bp_cfg.set_active_dept(dept)
    except Exception:
        pass


def _resolve_logged_in_dept() -> str | None:
    cid = ensure_browser_cid()
    session_dept = str(st.session_state.get("active_dept_id") or "").strip()
    if session_dept in DEPARTMENTS_CONFIG and st.session_state.get("_auth_verified_ok"):
        return session_dept
    try:
        token = str(st.query_params.get("auth") or "").strip()
    except Exception:
        token = ""
    dept = verify_auth_token(token, cid)
    if dept:
        st.session_state["active_dept_id"] = dept
        st.session_state["_auth_verified_ok"] = True
        return dept
    return None


def notify_bayyinah_ready() -> None:
    """إشارة جاهزية خفيفة إلى النافذة العليا بعد اكتمال واجهة التطبيق الفعلية."""
    components.html(
        """
<script>
(function () {
  function sendReady() {
    var payload = { type: "BAYYINAH_READY", source: "bayyinah" };
    try { window.top.postMessage("BAYYINAH_READY", "*"); } catch (e1) {}
    try { window.top.postMessage(payload, "*"); } catch (e2) {}
    try { window.parent.postMessage("BAYYINAH_READY", "*"); } catch (e3) {}
    try { window.parent.postMessage(payload, "*"); } catch (e4) {}
  }
  function uiReady() {
    try {
      var doc = window.parent && window.parent.document ? window.parent.document : document;
      return !!doc.querySelector('[data-testid="stAppViewContainer"]');
    } catch (err) {
      return true;
    }
  }
  var tries = 0;
  var timer = setInterval(function () {
    tries += 1;
    if (uiReady() || tries > 40) {
      clearInterval(timer);
      sendReady();
    }
  }, 120);
  sendReady();
})();
</script>
        """,
        height=0,
        width=0,
    )


def _render_department_login_gate() -> None:
    traffic_logo = _APP_DIR / "traffic_logo.png"
    st.html(
        """
        <style>
        @media screen {
        html, body, .stApp,
        [data-testid="stAppViewContainer"],
        [data-testid="stMain"] {
            direction: rtl !important;
        }
        /* بوابة الدخول فقط: إخفاء القائمة وشريط الأدوات أثناء شاشة الرمز */
        [data-testid="stSidebar"],
        [data-testid="stSidebarCollapsedControl"],
        [data-testid="collapsedControl"] { display: none !important; }
        [data-testid="stToolbar"],
        [data-testid="stDecoration"],
        #MainMenu,
        [data-testid="stHeader"] {
            display: none !important;
            height: 0 !important;
            background: transparent !important;
        }
        .stApp, [data-testid="stAppViewContainer"] {
            background: #f4f7fb !important;
        }
        [data-testid="stMainBlockContainer"],
        .main .block-container {
            max-width: 100% !important;
            padding-top: 5vh !important;
            padding-bottom: 2rem !important;
            padding-left: 16px !important;
            padding-right: 16px !important;
        }
        .st-key-bayyinah_login_card {
            width: min(420px, 100%) !important;
            max-width: 420px !important;
            margin: 0 auto !important;
            padding: 26px 22px 22px !important;
            border-radius: 18px !important;
            background: #ffffff !important;
            border: 1px solid #dbe3ee !important;
            box-shadow: 0 12px 28px rgba(15, 23, 42, 0.08) !important;
            color: #0f172a !important;
            box-sizing: border-box !important;
        }
        .st-key-bayyinah_login_card [data-testid="stVerticalBlock"] {
            width: 100% !important;
            align-items: stretch !important;
        }
        .st-key-bayyinah_login_card h1 {
            font-size: 1.28rem !important;
            line-height: 1.45 !important;
            margin: 10px 0 6px !important;
            color: #0f172a !important;
            font-weight: 800 !important;
            text-align: center !important;
        }
        .st-key-bayyinah_login_card p {
            color: #334155 !important;
            margin: 0 0 10px !important;
            font-size: 0.95rem !important;
            text-align: center !important;
        }
        .st-key-bayyinah_login_card [data-testid="stElementContainer"]:has([data-testid="stImage"]),
        .st-key-bayyinah_login_card [data-testid="stFullScreenFrame"]:has([data-testid="stImage"]),
        .st-key-bayyinah_login_card [data-testid="stImage"] {
            width: 100% !important;
            display: flex !important;
            justify-content: center !important;
        }
        .st-key-bayyinah_login_card [data-testid="stImage"] img {
            width: 108px !important;
            height: auto !important;
        }
        .st-key-bayyinah_login_card [data-testid="stForm"] {
            width: 100% !important;
            border: 0 !important;
            background: transparent !important;
            padding: 0 !important;
        }
        .st-key-bayyinah_login_card,
        .st-key-bayyinah_login_card input,
        .st-key-bayyinah_login_card label,
        .st-key-bayyinah_login_card [data-testid="stTextInput"] {
            direction: rtl !important;
            text-align: right !important;
        }
        .st-key-bayyinah_login_card [data-testid="stTextInput"] input {
            min-height: 44px !important;
            font-size: 16px !important;
            direction: rtl !important;
            text-align: right !important;
        }
        .st-key-bayyinah_login_card [data-testid="stTextInput"] input::placeholder {
            color: #475569 !important;
            opacity: 1 !important;
            -webkit-text-fill-color: #475569 !important;
        }
        .st-key-bayyinah_login_card [data-testid="stTextInput"] button {
            min-width: 44px !important;
            min-height: 44px !important;
            width: 44px !important;
            height: 44px !important;
        }
        .st-key-bayyinah_login_card [data-testid="stFormSubmitButton"] button,
        .st-key-bayyinah_login_card button[kind="primaryFormSubmit"],
        .st-key-bayyinah_login_card [data-testid="stBaseButton-primaryFormSubmit"] {
            width: 100% !important;
            min-height: 44px !important;
            font-size: 1rem !important;
            font-weight: 800 !important;
        }
        @media screen and (max-width: 640px) {
            [data-testid="stMainBlockContainer"],
            .main .block-container {
                padding-top: 2.2vh !important;
                padding-left: 10px !important;
                padding-right: 10px !important;
            }
            .st-key-bayyinah_login_card {
                width: 100% !important;
                max-width: 100% !important;
                padding: 18px 14px 16px !important;
                border-radius: 14px !important;
            }
            .st-key-bayyinah_login_card h1 {
                font-size: 1.12rem !important;
            }
            .st-key-bayyinah_login_card [data-testid="stImage"] img {
                width: 84px !important;
            }
        }
        }
        </style>
        """
    )
    components.html(
        """
<script>
(function () {
  try {
    var doc = window.parent && window.parent.document ? window.parent.document : document;
    doc.documentElement.lang = "ar";
    doc.documentElement.dir = "rtl";
    if (doc.body) doc.body.setAttribute("dir", "rtl");
    function localizeLoginChrome() {
      var map = {
        "Show password": "إظهار الرمز",
        "Hide password": "إخفاء الرمز",
        "Fullscreen": "ملء الشاشة"
      };
      doc.querySelectorAll("button[aria-label]").forEach(function (btn) {
        var current = btn.getAttribute("aria-label") || "";
        if (map[current]) btn.setAttribute("aria-label", map[current]);
        else if (current.indexOf("Fullscreen:") === 0) {
          btn.setAttribute("aria-label", "ملء الشاشة:" + current.slice(11));
        }
      });
      var skip = doc.querySelector('a[href="#stMain"], a[href="#main"]');
      if (skip && (skip.textContent || "").indexOf("Skip to main content") !== -1) {
        skip.textContent = "تخطي إلى المحتوى";
      }
    }
    localizeLoginChrome();
    setTimeout(localizeLoginChrome, 400);
    setTimeout(localizeLoginChrome, 1200);
  } catch (err) {}
})();
</script>
        """,
        height=0,
        width=0,
    )
    with st.container(key="bayyinah_login_card"):
        if traffic_logo.is_file():
            try:
                with st.container(horizontal_alignment="center"):
                    st.image(
                        str(traffic_logo),
                        width=108,
                        alt="شعار الإدارة العامة للمرور",
                    )
            except OSError:
                pass
        st.markdown("<h1>منظومة بينة الذكي للحوادث المرورية</h1>", unsafe_allow_html=True)
        st.markdown("<p>بوابة الدخول الرسمية — أدخل رمز القسم المعتمد</p>", unsafe_allow_html=True)
        with st.form("dept_pin_login_form", clear_on_submit=False):
            pin_value = st.text_input(
                "رمز الدخول الخاص بالقسم",
                type="password",
            )
            submitted = st.form_submit_button("دخول", type="primary", width="stretch")
        if submitted:
            _pin_digits_map = str.maketrans(
                "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",
                "01234567890123456789",
            )
            entered = str(pin_value or "").strip().translate(_pin_digits_map)
            entered = entered.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
            matched = None
            for dept_id, cfg in DEPARTMENTS_CONFIG.items():
                expected_pin = str(cfg.get("pin") or "")
                if len(entered) == len(expected_pin) and hmac.compare_digest(expected_pin, entered):
                    matched = dept_id
                    break
            if matched:
                cid = ensure_browser_cid()
                token = make_auth_token(matched, cid)
                st.session_state["active_dept_id"] = matched
                st.session_state["browser_cid"] = cid
                st.session_state["_auth_verified_ok"] = True
                st.query_params.clear()
                st.query_params["auth"] = token
                st.query_params["cid"] = cid
                configure_department_workspace(matched, cid)
                st.rerun()
            elif not entered:
                st.error("أدخل رمز القسم.")
            else:
                st.error("رمز الدخول غير صحيح. تحقق من رمز قسمك.")


def logout_department_session() -> None:
    """تسجيل خروج آمن: مسح auth من الرابط وتفريغ الجلسة دون تعيين مفاتيح ودجات."""
    try:
        st.query_params.clear()
    except Exception:
        pass
    for key in list(st.session_state.keys()):
        try:
            del st.session_state[key]
        except Exception:
            st.session_state.pop(key, None)


def render_department_sidebar_badge() -> None:
    dept_id = str(st.session_state.get("active_dept_id") or "").strip()
    cfg = DEPARTMENTS_CONFIG.get(dept_id) or {}
    name = cfg.get("name") or dept_id or "—"
    st.markdown(
        f"""
        <div style="margin:4px 0 12px;padding:10px 12px;border-radius:12px;
        background:#e8eef6;
        border:1px solid #dbe3ee;color:#0f172a;font-weight:700;text-align:center;">
        🏛️ {html.escape(str(name))}
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_department_logout_control() -> None:
    if st.button("تسجيل الخروج / تبديل الجهة", key="_dept_logout_btn", width="stretch"):
        st.session_state["_confirm_dept_logout"] = True
        st.rerun()
    if render_action_confirm(
        "_confirm_dept_logout",
        "تسجيل الخروج يمسح جلسة العمل الحالية. احفظ الملف في الأرشيف إن لزم قبل المتابعة.",
        "تأكيد الخروج",
        "_dept_logout_yes",
        "_dept_logout_no",
    ):
        logout_department_session()
        st.rerun()


sync_department_databases()
_active_login_dept = _resolve_logged_in_dept()
if not _active_login_dept:
    _render_department_login_gate()
    notify_bayyinah_ready()
    st.stop()
configure_department_workspace(_active_login_dept, ensure_browser_cid())
# ثبّت auth+cid في الرابط لدعم F5 — لا تجدّد التوقيع إن كان صالحاً (تفادي تغيّر exp كل دورة)
try:
    _cid_now = ensure_browser_cid()
    _existing_auth = str(st.query_params.get("auth") or "").strip()
    if verify_auth_token(_existing_auth, _cid_now) != _active_login_dept:
        st.query_params["auth"] = make_auth_token(_active_login_dept, _cid_now)
    if str(st.query_params.get("cid") or "") != _cid_now:
        st.query_params["cid"] = _cid_now
except Exception:
    pass
# === MULTI_DEPT_AUTH_END ===

# === BAYYINAH_PERSIST_HOOK_START ===
import bayyinah_persistence as _bayyinah_persist
import bayyinah_a4_fitter as _bayyinah_a4
_bayyinah_persist.set_active_dept(_active_login_dept)
_bayyinah_persist.init_archive_db(_active_login_dept)
_migration_notice = _bayyinah_persist.consume_auto_migration_notice(_active_login_dept)
if _migration_notice and int(_migration_notice.get("inserted") or 0) > 0:
    _migration_numbers = "، ".join(str(item) for item in (_migration_notice.get("inserted_accidents") or []))
    st.session_state["_archive_flash"] = (
        f"تم جلب {int(_migration_notice['inserted'])} ملفاً من الملفات والمسودات السابقة إلى الأرشيف."
        + (f" الأرقام: {_migration_numbers}." if _migration_numbers else "")
    )
_bayyinah_persist.activate(__file__)
_bayyinah_a4.install_report_fitter()
# === BAYYINAH_PERSIST_HOOK_END ===

# === PERSISTENT_AUTOSAVE_START ===
# نسخة احتياطية خفيفة بجانب المسودة اليدوية — مسار معزول لكل قسم.
def _persist_file_path() -> str:
    dept = str(st.session_state.get("active_dept_id") or "ardah").strip() or "ardah"
    if dept == "ardah":
        return str(_APP_DIR / ".bayyinah_saved_state.json")
    return str(_tenant_root(dept) / ".bayyinah_saved_state.json")


_PERSIST_FILE = _persist_file_path()
_PERSIST_SKIP_KEYS = frozenset({
    "state_initialized",
    "_persist_restored_ok",
    "_last_persisted_stamp",
    "_save_success_banner",
    "_sidebar_save_ok",
    "confirm_clear",
    "mobile_gallery_uploader",
    "video_bulk_files",
})
_PERSIST_SKIP_PREFIXES = (
    "FormSubmitter:",
    "button",
    "_persist",
    "_top_cmd_",
    "_sidebar_save",
    "mobile_gallery_uploader_",
    "clip_file_",
    "camera_input_",
)

def _is_persist_file_camera_key(key: str) -> bool:
    ks = str(key or "")
    if ks in ("mobile_gallery_uploader", "video_bulk_files"):
        return True
    if ks.startswith("mobile_gallery_uploader_") or ks.startswith("clip_file_") or ks.startswith("camera_input_"):
        return True
    if ks.endswith("_uploader") or ks.endswith("_camera") or "camera_input" in ks:
        return True
    return False

_BAYYINAH_JSON_DATA_WHITELIST = frozenset({
    SAVED_ACC_NUMBER, SAVED_ACC_LOCATION, SAVED_ACC_CAUSE,
    "p1_acc_number", "p1_acc_location", "p1_acc_cause",
    "hijri_date", "p1_acc_date", "p1_acc_time", "hijri_manual_date",
    "p1_acc_type", "p1_acc_weather", "p1_acc_injuries", "p1_acc_deaths",
    "p1_parties_records", "p1_vehicles_records", "parties", "vehicles",
    DELETED_VEHICLE_LABELS_KEY,
    "selected_articles", "accident_results", "technical_description",
    "legal_opinion", "p1_reasons", "p2_reasons", "liability_html",
    SAVED_OPINION_TEXT,
    "accident_nature", "rights_status", "gallery_photos", "accident_photos_data",
    "active_tab", "last_saved_time", "acc_loc_value",
    *TAB3_LOCKED_SAVED_KEYS,
    *TAB3_LOCKED_MANUAL_KEYS,
    *TAB3_LOCKED_REV_KEYS,
    *RESULTS_EXTRA_SAVED_KEYS,
    *PROCEDURES_PERSIST_KEYS,
})
EXPLICIT_DATA_KEYS = EXPLICIT_DATA_KEYS | frozenset(
    key for key in _BAYYINAH_JSON_DATA_WHITELIST
    if key and not _is_widget_control_key(key)
)

def _is_persist_ui_widget_key(key: str) -> bool:
    ks = str(key or "")
    if _is_widget_control_key(ks) or _is_picker_subkey(ks) or _is_persist_file_camera_key(ks):
        return True
    if ks in WIDGET_TO_SAVED_ACC or ks in ("p1_acc_type_choice", "p1_acc_weather_choice"):
        return True
    if ks in RESULTS_EXTRA_WIDGET_KEYS:
        return True
    # ودجات text_area المقفلة + أزرار الحفظ/الاستعادة — ليست بيانات
    if "_ta_" in ks or ks.startswith("restore_auto_"):
        return True
    if ks.startswith("procedures_save_") or ks.startswith("procedures_restore_"):
        return True
    kl = ks.lower()
    if ks.startswith("FormSubmitter:") or "download" in kl or "form_submit" in kl:
        return True
    if "_btn_" in kl or "button" in kl or ks.endswith("_editor") or "data_editor" in kl:
        return True
    if ks.endswith("_manual_in") or ks.endswith("_sel_month_ui") or ks.endswith("_sel_year_ui"):
        return True
    if "_lux_" in ks:
        return True
    return False

def _save_bayyinah_state():
    """نسخة احتياطية JSON — whitelist بيانات فقط بلا مفاتيح ودجات."""
    data = {}
    # ادفع الودجات → saved_acc_* قبل الحفظ
    for widget_key, saved_key in WIDGET_TO_SAVED_ACC.items():
        if widget_key in st.session_state and not _is_blank_p1_value(st.session_state.get(widget_key)):
            st.session_state[saved_key] = st.session_state.get(widget_key)
    for ks in _BAYYINAH_JSON_DATA_WHITELIST:
        if ks not in st.session_state:
            continue
        if _is_persist_ui_widget_key(ks):
            continue
        v = st.session_state.get(ks)
        if hasattr(v, "to_dict"):
            try:
                data[ks] = {"__df_records__": v.to_dict("records")}
                continue
            except Exception:
                pass
        try:
            json.dumps(v, ensure_ascii=False, default=str)
            data[ks] = v
        except Exception:
            continue
    try:
        persist_path = _persist_file_path()
        Path(persist_path).parent.mkdir(parents=True, exist_ok=True)
        with open(persist_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, default=str)
        return True
    except Exception:
        return False

def _load_bayyinah_state_once():
    """استعادة whitelist فقط — بلا حلقة تعيين على كل مفاتيح الجلسة."""
    if st.session_state.get("_persist_restored_ok"):
        return
    st.session_state["_persist_restored_ok"] = True
    persist_path = _persist_file_path()
    if not os.path.exists(persist_path):
        return
    # إن وُجدت مسودة يدوية فهي المصدر المعتمد عند init_and_load_state
    if os.path.exists(get_draft_file_path()):
        return
    try:
        with open(persist_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return
        data = _filter_loaded_mapping(data)
        for k, v in data.items():
            ks = str(k)
            if ks not in _BAYYINAH_JSON_DATA_WHITELIST:
                continue
            if _is_persist_ui_widget_key(ks) or ks in _PERSIST_SKIP_KEYS:
                # رحّل p1_acc_* → saved_acc_*
                if ks in WIDGET_TO_SAVED_ACC and not _is_blank_p1_value(v):
                    saved_key = WIDGET_TO_SAVED_ACC[ks]
                    if saved_key not in st.session_state or _is_blank_p1_value(st.session_state.get(saved_key)):
                        st.session_state[saved_key] = v
                continue
            if ks in st.session_state and not _is_blank_p1_value(st.session_state.get(ks)):
                continue
            if isinstance(v, dict) and "__df_records__" in v:
                try:
                    _assign_session_if_allowed(ks, pd.DataFrame(v["__df_records__"]))
                except Exception:
                    _assign_session_if_allowed(ks, v["__df_records__"])
            else:
                _assign_session_if_allowed(ks, v)
    except Exception:
        pass

def _clear_bayyinah_saved_state():
    try:
        persist_path = _persist_file_path()
        if os.path.exists(persist_path):
            os.remove(persist_path)
    except Exception:
        pass
    dept = str(st.session_state.get("active_dept_id") or "ardah").strip() or "ardah"
    if dept == "ardah":
        for stale in ("bayyinah_saved_state.json",):
            try:
                p = os.path.join(os.path.dirname(os.path.abspath(__file__)), stale)
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass

_load_bayyinah_state_once()
# === PERSISTENT_AUTOSAVE_END ===

st.markdown("""<style id="tags-contrast-only">
@media screen {
  /* شرائح MultiSelect: كحلي مطفي مريح للعين */
  html body div#root [data-testid="stAppViewContainer"] [data-testid="stMultiSelect"] span[data-baseweb="tag"],
  html body div#root [data-testid="stAppViewContainer"] span[data-baseweb="tag"],
  html body div#root [data-testid="stAppViewContainer"] [data-baseweb="tag"] {
    background: #102a43 !important;
    background-color: #102a43 !important;
    background-image: none !important;
    color: #f8fafc !important;
    border: 1px solid #3b82f6 !important;
    box-shadow: none !important;
    text-shadow: none !important;
    font-weight: 700 !important;
    height: auto !important;
    min-height: 28px !important;
    white-space: normal !important;
    line-height: 1.6 !important;
    max-width: 100% !important;
    border-radius: 8px !important;
    padding: 6px 12px !important;
    margin: 4px 0 !important;
  }
  html body div#root [data-testid="stAppViewContainer"] span[data-baseweb="tag"] *,
  html body div#root [data-testid="stAppViewContainer"] [data-baseweb="tag"] * {
    background: transparent !important;
    background-color: transparent !important;
    color: #f8fafc !important;
    -webkit-text-fill-color: #f8fafc !important;
    border: none !important;
    box-shadow: none !important;
    text-shadow: none !important;
    font-weight: 700 !important;
  }
  html body div#root [data-testid="stAppViewContainer"] span[data-baseweb="tag"] svg,
  html body div#root [data-testid="stAppViewContainer"] [data-baseweb="tag"] svg,
  html body div#root [data-testid="stAppViewContainer"] [data-baseweb="tag"] [role="presentation"] {
    color: #93c5fd !important;
    fill: #93c5fd !important;
  }
}
</style>""", unsafe_allow_html=True)

def render_device_bootstrap():
    """تهيئة مخفية (height=0): PWA + إخفاء شارات Streamlit Cloud الحمراء/حساب GitHub دون مساس بـ #root أو iframe التطبيق."""
    components.html(
        """
<script>
(function () {
  try {
    if (window.frameElement) {
      var wrap = window.frameElement.closest('[data-testid="stElementContainer"], .element-container');
      if (wrap) {
        wrap.style.cssText = "height:0!important;min-height:0!important;margin:0!important;padding:0!important;overflow:hidden!important;border:0!important;";
      }
      try {
        window.frameElement.style.cssText = "height:0!important;min-height:0!important;border:0!important;position:absolute!important;opacity:0!important;pointer-events:none!important;";
      } catch (eFrame) {}
    }
  } catch (eCollapse) {}

  function hardenParentChrome(doc) {
    try {
      if (!doc || !doc.documentElement) return;
      doc.documentElement.lang = "ar";
      doc.documentElement.dir = "rtl";
      if (doc.body) {
        doc.body.setAttribute("dir", "rtl");
      }
      var frames = doc.querySelectorAll('iframe[title="st.iframe"]');
      for (var i = 0; i < frames.length; i++) {
        var frame = frames[i];
        var rect = frame.getBoundingClientRect();
        if (rect.height > 0 && rect.height <= 4) {
          frame.style.cssText = "height:0!important;min-height:0!important;border:0!important;box-shadow:none!important;opacity:0!important;pointer-events:none!important;";
          var wrap = frame.closest('[data-testid="stElementContainer"], .element-container');
          if (wrap) {
            wrap.style.cssText = "height:0!important;min-height:0!important;margin:0!important;padding:0!important;overflow:hidden!important;border:0!important;";
          }
        }
      }
    } catch (errChrome) {}
  }

  function hideStreamlitCloudBadges(doc) {
    try {
      if (!doc || !doc.head) return;
      var STYLE_ID = "hide-st-cloud-badges";
      var cssText = [
        '[class*="viewerBadge"],',
        '[class*="_viewerBadge"],',
        '[class*="_link_gzau3"],',
        '[class*="profileContainer"],',
        '[class*="_profileContainer"],',
        '[class*="profilePreview"],',
        '[class*="_profilePreview"],',
        'a[href*="streamlit.io"],',
        'a[href*="share.streamlit.io/user"],',
        'img[src*="avatars.githubusercontent.com"],',
        '[data-testid="manage-app-button"],',
        '[data-testid="stToolbar"],',
        'footer',
        '{',
        '  display: none !important;',
        '  visibility: hidden !important;',
        '  opacity: 0 !important;',
        '  pointer-events: none !important;',
        '  width: 0 !important;',
        '  height: 0 !important;',
        '}'
      ].join("\\n");
      var styleEl = doc.getElementById(STYLE_ID);
      if (!styleEl) {
        styleEl = doc.createElement("style");
        styleEl.id = STYLE_ID;
        doc.head.appendChild(styleEl);
      }
      if (styleEl.textContent !== cssText) styleEl.textContent = cssText;
    } catch (errStyle) {}
  }

  try {
    var parentWin = null;
    var topWin = null;
    try { parentWin = window.parent; } catch (eP) { parentWin = null; }
    try { topWin = window.top; } catch (eT) { topWin = null; }
    if (parentWin && parentWin.document) {
      hideStreamlitCloudBadges(parentWin.document);
      hardenParentChrome(parentWin.document);
      setTimeout(function () { hardenParentChrome(parentWin.document); }, 400);
      setTimeout(function () { hardenParentChrome(parentWin.document); }, 1200);
      setTimeout(function () { hardenParentChrome(parentWin.document); }, 2500);
    }
    if (topWin && topWin.document && (!parentWin || topWin.document !== parentWin.document)) {
      hideStreamlitCloudBadges(topWin.document);
      hardenParentChrome(topWin.document);
    }
  } catch (errDocs) {}

  // PWA manifest / service worker (آمن على localhost)
  try {
    var parentWin2 = window.parent;
    if (parentWin2 && parentWin2.document && parentWin2.document.head) {
      if (!parentWin2.document.querySelector('link[rel="manifest"][data-bayyinah-manifest]')) {
        var link = parentWin2.document.createElement("link");
        link.rel = "manifest";
        link.href = new parentWin2.URL("app/static/manifest.json", parentWin2.location.href).href;
        link.setAttribute("data-bayyinah-manifest", "1");
        parentWin2.document.head.appendChild(link);
      }
      if (!parentWin2.document.querySelector('link[rel="apple-touch-icon"][data-bayyinah-apple]')) {
        var apple = parentWin2.document.createElement("link");
        apple.rel = "apple-touch-icon";
        apple.href = new parentWin2.URL("app/static/apple-touch-icon.png", parentWin2.location.href).href;
        apple.setAttribute("data-bayyinah-apple", "1");
        parentWin2.document.head.appendChild(apple);
      }
      if ("serviceWorker" in parentWin2.navigator && !parentWin2.__bayyinahSwRegistered) {
        parentWin2.__bayyinahSwRegistered = true;
        parentWin2.navigator.serviceWorker
          .register(new parentWin2.URL("app/static/sw.js", parentWin2.location.href).href)
          .catch(function () {});
      }
      if (!parentWin2.__bayyinahInstallBound) {
        parentWin2.__bayyinahInstallBound = true;
        parentWin2.addEventListener("beforeinstallprompt", function (event) {
          event.preventDefault();
          parentWin2.deferredPrompt = event;
        });
      }
    }
  } catch (errPwa) {}
})();
</script>
        """,
        height=0,
        width=0,
    )


render_device_bootstrap()


def _github_https_repo_url() -> str:
    """يستخرج رابط مستودع GitHub من origin دون كشف أي رمز دخول."""
    fallback = "https://github.com/fhadvpn-byte/accident-kroky"
    raw = ""
    try:
        import subprocess
        raw = subprocess.check_output(
            ["git", "remote", "get-url", "origin"],
            cwd=str(_APP_DIR),
            stderr=subprocess.DEVNULL,
            timeout=3,
            text=True,
        ).strip()
    except Exception:
        raw = ""
    raw = str(raw or "").strip()
    if raw.startswith("git@github.com:"):
        raw = "https://github.com/" + raw.split(":", 1)[1]
    if "@github.com/" in raw:
        raw = "https://github.com/" + raw.split("@github.com/", 1)[1]
    if raw.endswith(".git"):
        raw = raw[:-4]
    if raw.startswith("https://github.com/") and raw.count("/") >= 4:
        return raw.rstrip("/")
    return fallback


def _bayyinah_apk_download_url() -> str:
    return _github_https_repo_url() + "/releases/latest/download/Bayyinah.apk"


def _windows_desktop_icon_b64() -> str:
    """أيقونة 64x64 خفيفة مضمّنة داخل مشغّل ويندوز دون تنزيل من Streamlit Cloud."""
    source = _APP_DIR / "static" / "icon.ico"
    if not source.is_file():
        source = _APP_DIR / "static" / "icon-192.png"
    with Image.open(source) as image:
        frame = image.convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        frame.save(buffer, format="ICO", sizes=[(64, 64)])
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _windows_desktop_bat_bytes() -> bytes:
    """ملف Windows ASCII ينشئ اختصار منظومة بينة ويفتح الرابط الرئيسي كنافذة مستقلة."""
    icon_b64 = _windows_desktop_icon_b64()
    chunks = [icon_b64[index:index + 900] for index in range(0, len(icon_b64), 900)]
    write_lines = []
    for index, chunk in enumerate(chunks):
        redirect = ">" if index == 0 else ">>"
        write_lines.append(f'{redirect}"%INSTALL_DIR%\\bayyinah.b64" echo {chunk}')
    writes = "\r\n".join(write_lines)
    bat = (
        "@echo off\r\n"
        "setlocal EnableExtensions\r\n"
        f'set "APP_URL={_BAYYINAH_APP_URL}"\r\n'
        'set "INSTALL_DIR=%LOCALAPPDATA%\\Bayyinah"\r\n'
        'if not exist "%INSTALL_DIR%" mkdir "%INSTALL_DIR%"\r\n'
        f"{writes}\r\n"
        "powershell -NoProfile -ExecutionPolicy Bypass -Command "
        "\"$dir=Join-Path $env:LOCALAPPDATA 'Bayyinah'; "
        "$icon=Join-Path $dir 'bayyinah.ico'; "
        "$b64File=Join-Path $dir 'bayyinah.b64'; "
        "$b64=((Get-Content $b64File) -join '').Trim(); "
        "[IO.File]::WriteAllBytes($icon,[Convert]::FromBase64String($b64)); "
        "Remove-Item -Force $b64File -ErrorAction SilentlyContinue; "
        "$name=-join ([char[]](0x0645,0x0646,0x0638,0x0648,0x0645,0x0629,0x0020,0x0628,0x064A,0x0646,0x0629)); "
        "$browser=$null; "
        "$candidates=@("
        "(Join-Path $env:ProgramFiles 'Microsoft\\Edge\\Application\\msedge.exe'), "
        "(Join-Path ${env:ProgramFiles(x86)} 'Microsoft\\Edge\\Application\\msedge.exe'), "
        "(Join-Path $env:ProgramFiles 'Google\\Chrome\\Application\\chrome.exe'), "
        "(Join-Path ${env:ProgramFiles(x86)} 'Google\\Chrome\\Application\\chrome.exe'), "
        "(Join-Path $env:LOCALAPPDATA 'Google\\Chrome\\Application\\chrome.exe')"
        "); "
        "foreach($c in $candidates){ if($c -and (Test-Path $c)){ $browser=$c; break } }; "
        "if(-not $browser){ exit 1 }; "
        "$desktop=[Environment]::GetFolderPath('Desktop'); "
        "$start=Join-Path $env:APPDATA 'Microsoft\\Windows\\Start Menu\\Programs'; "
        "$shell=New-Object -ComObject WScript.Shell; "
        "foreach($folder in @($desktop,$start)){ "
        "$lnk=Join-Path $folder ($name + '.lnk'); "
        "$s=$shell.CreateShortcut($lnk); "
        "$s.TargetPath=$browser; "
        "$s.Arguments='--app=' + $env:APP_URL; "
        "$s.WorkingDirectory=$dir; "
        "$s.WindowStyle=1; "
        "$s.Description=$name; "
        "if(Test-Path $icon){ $s.IconLocation=$icon + ',0' }; "
        "$s.Save() "
        "}; "
        "Start-Process -FilePath $browser -ArgumentList @('--app=' + $env:APP_URL)\"\r\n"
        "echo Bayyinah shortcut created.\r\n"
        "endlocal\r\n"
    )
    data = bat.encode("ascii")
    if data.startswith(b"\xef\xbb\xbf"):
        raise RuntimeError("desktop launcher must not include a UTF-8 BOM")
    return data


def render_bayyinah_install_sidebar() -> None:
    apk_url = _bayyinah_apk_download_url()
    with st.container(key="glow-install-bayyinah"):
        st.subheader("تثبيت تطبيق بينة (أندرويد + كمبيوتر)")
        st.link_button(
            "تحميل تطبيق الأندرويد (Bayyinah.apk)",
            apk_url,
            use_container_width=True,
        )
        st.download_button(
            "تثبيت نسخة الكمبيوتر (Windows)",
            data=_windows_desktop_bat_bytes(),
            file_name="Bayyinah-Desktop.bat",
            mime="application/x-bat",
            use_container_width=True,
            key="_download_bayyinah_desktop_bat",
        )


# قائمة جانبية يمنى ثابتة (مفتوحة دائماً في DOM) + زر طي مخصص عبر body.bayanah-sb-closed
st.markdown("""
<style id="bayyinah-rtl-sidebar-unified">
/* إخفاء شريط أدوات ستريملت العلوي ومقبض التحجيم المسبب للخط العمودي */
[data-testid="stToolbar"],
[data-testid="stDecoration"],
#MainMenu,
[data-testid="stSidebarResizeHandle"],
section[data-testid="stSidebar"] div[style*="col-resize"],
[data-testid="stSidebarCollapseButton"] {
  display: none !important;
}
/* إبقاء زر التوسيع الداخلي لستريملت موجوداً في الـ DOM للنقر البرمجي التلقائي دون تشويه الشاشة */
header[data-testid="stHeader"] {
  background: transparent !important;
  height: 0 !important;
  min-height: 0 !important;
  overflow: visible !important;
}
[data-testid="stSidebarCollapsedControl"],
[data-testid="collapsedControl"] {
  opacity: 0 !important;
  pointer-events: none !important;
  position: fixed !important;
  top: -200px !important;
}
/* تثبيت القائمة الجانبية دائماً في أقصى اليمين كدرج سلس لا يختفي محتواه أبداً */
section[data-testid="stSidebar"] {
  display: block !important;
  visibility: visible !important;
  opacity: 1 !important;
  position: fixed !important;
  top: 0 !important;
  right: 0 !important;
  left: auto !important;
  width: 310px !important;
  min-width: 310px !important;
  max-width: 85vw !important;
  height: 100vh !important;
  height: 100dvh !important;
  margin: 0 !important;
  padding-top: 48px !important;
  transform: translateX(0%) !important;
  transition: transform 0.25s ease-in-out !important;
  z-index: 999990 !important;
  overflow-y: auto !important;
  overflow-x: hidden !important;
  border-left: 1px solid rgba(56, 189, 248, 0.4) !important;
  box-shadow: -6px 0 24px rgba(0, 0, 0, 0.45) !important;
  background: #0a192f !important;
}
/* عند إخفاء القائمة بزرنا المخصص تنزلق لخارج يمين الشاشة 100% بدون أي خط أو شريط تمرير */
body.bayanah-sb-closed section[data-testid="stSidebar"] {
  transform: translateX(105%) !important;
  box-shadow: none !important;
  pointer-events: none !important;
}
/* موازنة عرض الصفحة الرئيسية على الكمبيوتر بحيث تظهر القائمة اليمنى بجانبها دون قص أو تغطية */
[data-testid="stAppViewContainer"],
[data-testid="stMain"] {
  margin: 0 !important;
  width: 100% !important;
  max-width: 100% !important;
}
@media (min-width: 992px) {
  body:not(.bayanah-sb-closed) [data-testid="stMain"] .block-container {
    padding-right: 330px !important;
    transition: padding-right 0.25s ease-in-out !important;
  }
}
</style>
""", unsafe_allow_html=True)

# زر قائمة خفيف لمرة واحدة — بدون MutationObserver / setInterval
st.components.v1.html("""
<script>
(function() {
  try {
    var doc = window.parent.document;
    setTimeout(function() {
      try {
        var sb = doc.querySelector('section[data-testid="stSidebar"]');
        if (sb && sb.getAttribute('aria-expanded') === 'false') {
          var expBtn = doc.querySelector('[data-testid="stExpandSidebarButton"], [data-testid="stSidebarCollapsedControl"] button, [data-testid="collapsedControl"] button');
          if (expBtn) expBtn.click();
        }
      } catch(e) {}
    }, 400);
    if (!doc.getElementById('bayanah-right-menu-toggle')) {
      if (window.parent.innerWidth < 992) {
        doc.body.classList.add('bayanah-sb-closed');
      }
      var btn = doc.createElement('button');
      btn.id = 'bayanah-right-menu-toggle';
      btn.type = 'button';
      function updateLabel() {
        var closed = doc.body.classList.contains('bayanah-sb-closed');
        btn.innerHTML = closed ? '☰ بيانات القسم' : '✕ إخفاء القائمة';
      }
      btn.style.cssText = 'position:fixed;top:10px;right:12px;z-index:9999999;min-height:44px;padding:10px 14px;border-radius:10px;font-family:Tajawal,Arial,sans-serif;font-weight:700;font-size:13px;cursor:pointer;background:#ffffff;color:#0f172a;border:1px solid #0284c7;box-shadow:0 4px 12px rgba(15,23,42,0.12);';
      updateLabel();
      btn.onclick = function() {
        doc.body.classList.toggle('bayanah-sb-closed');
        updateLabel();
        var sb = doc.querySelector('section[data-testid="stSidebar"]');
        if (!doc.body.classList.contains('bayanah-sb-closed') && sb && sb.getAttribute('aria-expanded') === 'false') {
          var expBtn = doc.querySelector('[data-testid="stExpandSidebarButton"], [data-testid="stSidebarCollapsedControl"] button, [data-testid="collapsedControl"] button');
          if (expBtn) expBtn.click();
        }
      };
      doc.body.appendChild(btn);
    }
    if (!window.parent.__bayanahSidebarResizeBound) {
      window.parent.__bayanahSidebarResizeBound = true;
      window.parent.addEventListener('resize', function() {
        try {
          if (window.parent.innerWidth < 992) {
            doc.body.classList.add('bayanah-sb-closed');
            var toggleBtn = doc.getElementById('bayanah-right-menu-toggle');
            if (toggleBtn) toggleBtn.innerHTML = '☰ بيانات القسم';
          }
        } catch (e) {}
      });
    }
    if (!doc.getElementById('bayanah-top-shield')) {
      var shield = doc.createElement('div');
      shield.id = 'bayanah-top-shield';
      doc.body.appendChild(shield);
    }
    function replaceVisibleText(root, pairs) {
      if (!root) return;
      var walker = doc.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      var node;
      while ((node = walker.nextNode())) {
        var value = node.nodeValue || '';
        var next = value;
        for (var i = 0; i < pairs.length; i++) {
          if (next.indexOf(pairs[i][0]) !== -1) next = next.split(pairs[i][0]).join(pairs[i][1]);
        }
        if (next !== value) node.nodeValue = next;
      }
    }
    function localizeStreamlitChrome() {
      var pairs = [
        ['Drag and drop file here', 'اسحب الملف وأفلته هنا'],
        ['Drag and drop files here', 'اسحب الملفات وأفلتها هنا'],
        ['400MB per file', 'حتى 400 ميجابايت لكل ملف'],
        ['200MB per file', 'حتى 200 ميجابايت لكل ملف'],
        ['Upload', 'رفع']
      ];
      doc.querySelectorAll('[data-testid="stFileUploaderDropzone"], [data-testid="stFileUploaderDropzone"] button').forEach(function(el) {
        replaceVisibleText(el, pairs);
        if (el.tagName === 'BUTTON' && (el.getAttribute('aria-label') || '') === 'Upload') {
          el.setAttribute('aria-label', 'رفع');
        }
      });
      var ariaMap = {
        'Show password': 'إظهار الرمز',
        'Hide password': 'إخفاء الرمز',
        'Open': 'فتح القائمة',
        'Clear value': 'مسح القيمة',
        'Clear all': 'مسح الكل',
        'Increment': 'زيادة',
        'Decrement': 'إنقاص',
        'Fullscreen': 'ملء الشاشة'
      };
      doc.querySelectorAll('button[aria-label], a[aria-label], [role="button"][aria-label]').forEach(function(el) {
        var current = el.getAttribute('aria-label') || '';
        if (ariaMap[current]) {
          el.setAttribute('aria-label', ariaMap[current]);
          return;
        }
        if (current.indexOf('Remove ') === 0) {
          el.setAttribute('aria-label', 'إزالة ' + current.slice(7));
        } else if (current.indexOf('Fullscreen:') === 0) {
          el.setAttribute('aria-label', 'ملء الشاشة:' + current.slice(11));
        }
      });
      var skip = doc.querySelector('a[href="#stMain"], a[href="#main"]');
      if (skip && (skip.textContent || '').indexOf('Skip to main content') !== -1) {
        skip.textContent = 'تخطي إلى المحتوى';
      }
      doc.querySelectorAll('button').forEach(function(btn) {
        if ((btn.innerText || '').trim() === '✖') {
          var row = btn.closest('[data-testid="stHorizontalBlock"]');
          if (row) row.classList.add('bayyinah-action-row');
        }
      });
    }
    localizeStreamlitChrome();
    setTimeout(localizeStreamlitChrome, 400);
    setTimeout(localizeStreamlitChrome, 1200);
    if (!doc.documentElement.dataset.bayyinahChromeWatch) {
      doc.documentElement.dataset.bayyinahChromeWatch = '1';
      var chromeTimer = null;
      var observer = new MutationObserver(function() {
        if (chromeTimer) return;
        chromeTimer = setTimeout(function() {
          chromeTimer = null;
          localizeStreamlitChrome();
        }, 80);
      });
      observer.observe(doc.body, {childList: true, subtree: true});
    }
  } catch (err) {}
})();
</script>
""", height=0)


# تنسيق واجهة البرنامج باللون الأخضر الرسمي
st.markdown("""
<style>
    @import url('https://fonts.googleapis.com/css2?family=Tajawal:wght@400;700&display=swap');
    html, body, [class*="css"] {
        font-family: 'Tajawal', sans-serif;
        direction: rtl;
        text-align: right;
    }
    [data-testid*="icon"],
    [data-testid="stIconMaterial"],
    .material-symbols-rounded,
    span[translate="no"],
    [class*="css"] [data-testid*="icon"],
    [class*="css"] .material-symbols-rounded,
    [class*="css"] span[translate="no"] {
        font-family: "Material Symbols Rounded" !important;
        direction: ltr;
        text-align: center;
    }
    svg {
        direction: ltr;
    }
    .stApp,
    [data-testid="stAppViewContainer"] {
        background: #0a192f !important;
        color: #e2eafc;
    }
    [data-testid="stLogo"],
    [data-testid="stLogoSpacer"] {
        display: none !important;
        height: 0 !important;
        min-height: 0 !important;
        margin: 0 !important;
        padding: 0 !important;
    }
    .main .block-container {
        max-width: 100% !important;
        width: 100% !important;
    }
    h1, h2, h3,
    [data-testid="stHeading"],
    [data-testid="stHeading"] h1,
    [data-testid="stHeading"] h2,
    [data-testid="stHeading"] h3,
    [data-testid="stHeading"] span,
    [data-testid="stWidgetLabel"] p,
    [data-testid="stCaptionContainer"] p {
        color: #e2eafc !important;
        font-family: 'Tajawal', sans-serif;
    }
    .glow-container,
    [class*="st-key-glow"] {
        background: rgba(255, 255, 255, 0.03);
        border: 1px solid rgba(0, 242, 254, 0.45);
        border-radius: 16px;
        padding: 16px 18px;
        margin-bottom: 14px;
        box-shadow: 0 0 18px rgba(0, 242, 254, 0.28), inset 0 0 12px rgba(79, 172, 254, 0.08);
    }
    .bayyinah-hero {
        direction: rtl;
        display: flex;
        align-items: center;
        gap: 22px;
        background:
            linear-gradient(145deg, #071422 0%, #0a192f 58%, #102a43 100%) padding-box,
            linear-gradient(120deg, #00f2fe, #4facfe) border-box;
        border: 2px solid transparent;
        border-radius: 18px;
        padding: 18px 22px;
        margin: 4px 0 16px;
        box-shadow: 0 0 22px rgba(0, 242, 254, 0.45), 0 0 48px rgba(79, 172, 254, 0.28);
    }
    .bayyinah-logo-ring {
        width: 112px;
        height: 112px;
        flex: 0 0 112px;
        border-radius: 50%;
        display: flex;
        align-items: center;
        justify-content: center;
        text-align: center;
        line-height: 1.25;
        font-weight: 700;
        font-size: 14px;
        color: #e8f7ff;
        background: radial-gradient(circle at 40% 35%, #16365c, #071422 72%);
        border: 2px solid #4facfe;
        box-shadow: 0 0 16px #00f2fe, 0 0 34px rgba(79, 172, 254, 0.75);
    }
    .bayyinah-logo-ring img {
        width: 94px;
        height: 94px;
        border-radius: 50%;
        object-fit: cover;
    }
    .logo-fallback { display: none; font-weight: 700; line-height: 1.25; }
    .bayyinah-logo-ring.show-fallback .logo-fallback { display: block; }
    .bh-word {
        color: #ffffff;
        font-size: 34px;
        font-weight: 700;
        letter-spacing: 1px;
        text-shadow: 0 0 14px rgba(0, 242, 254, 0.85);
        line-height: 1.1;
    }
    .bh-1 { color: #00f2fe; font-size: 22px; font-weight: 700; text-shadow: 0 0 12px rgba(0, 242, 254, 0.75); }
    .bh-2 { color: #ffffff; font-size: 18px; font-weight: 700; letter-spacing: 3px; margin-top: 2px; }
    .bh-3 { color: #e2eafc; font-size: 22px; font-weight: 700; margin-top: 2px; }
    .bh-4 { color: #b7d4f0; font-size: 15px; font-weight: 700; margin-top: 4px; }
    [data-testid="stVerticalBlockBorderWrapper"],
    [data-testid="stExpander"],
    [data-testid="stDataFrame"],
    [data-testid="stDataEditor"],
    [data-testid="stFileUploader"] section,
    [data-testid="stAlert"],
    iframe[title="st.iframe"] {
        border-radius: 14px !important;
        box-shadow: 0 0 16px rgba(0, 242, 254, 0.22) !important;
    }
    [data-testid="stTextInput"] [data-baseweb="input"],
    [data-testid="stNumberInput"] [data-baseweb="input"],
    [data-testid="stDateInput"] [data-baseweb="input"],
    [data-testid="stTimeInput"] [data-baseweb="input"],
    [data-testid="stTextArea"] [data-baseweb="textarea"],
    [data-testid="stTextArea"] [data-baseweb="base-input"],
    [data-testid="stSelectbox"] [data-baseweb="select"] > div,
    [data-testid="stDateInput"] [data-baseweb="select"] > div,
    [data-testid="stTimeInput"] [data-baseweb="select"] > div,
    [data-testid="stTextInputRootElement"],
    [data-testid="stTextAreaRootElement"],
    [data-testid="stNumberInputContainer"],
    [data-testid="stSelectbox"] .react-aria-ComboBox > div,
    [data-testid="stSelectboxVirtualDropdown"] {
        background: linear-gradient(180deg, #1b6cb8 0%, #14508f 100%) !important;
        color: #f7fcff !important;
        border: 1px solid #7ad7ff !important;
        border-radius: 10px !important;
        box-shadow: 0 0 14px rgba(0, 229, 255, 0.34), inset 0 0 10px rgba(0, 242, 254, 0.12) !important;
    }
    /* صندوق MultiSelect الخارجي: كحلي مطفي بدون تدرج أو توهج */
    [data-testid="stMultiSelect"] [data-baseweb="select"] > div,
    [data-testid="stMultiSelect"] .react-aria-ComboBox > div,
    [data-testid="stMultiSelectVirtualDropdown"] {
        background: #0a1929 !important;
        background-color: #0a1929 !important;
        background-image: none !important;
        color: #f8fafc !important;
        border: 1px solid #1e4976 !important;
        border-radius: 10px !important;
        box-shadow: none !important;
    }
    [data-testid="stRadioOption"] {
        background: #0f293a !important;
        border: 1px solid #38bdf8 !important;
        border-radius: 10px !important;
        padding: 6px 12px !important;
        color: #ffffff !important;
    }
    [data-testid="stTextInput"] input,
    [data-testid="stTextArea"] textarea,
    [data-testid="stNumberInput"] input,
    [data-testid="stDateInput"] input,
    [data-testid="stTimeInput"] input,
    [data-testid="stSelectbox"] input,
    [data-testid="stMultiSelect"] input {
        background: transparent !important;
        color: #f8fafc !important;
        -webkit-text-fill-color: #f8fafc !important;
        caret-color: #93c5fd !important;
        border: 0 !important;
        box-shadow: none !important;
    }
    [data-testid="stTextInput"] input::placeholder,
    [data-testid="stTextArea"] textarea::placeholder,
    [data-testid="stNumberInput"] input::placeholder,
    [data-testid="stSelectbox"] input::placeholder,
    [data-testid="stMultiSelect"] input::placeholder {
        color: #94a3b8 !important;
        -webkit-text-fill-color: #94a3b8 !important;
        opacity: 1 !important;
    }
    [data-testid="stTextInput"] input:-webkit-autofill,
    [data-testid="stTextArea"] textarea:-webkit-autofill,
    [data-testid="stNumberInput"] input:-webkit-autofill {
        -webkit-box-shadow: 0 0 0 1000px #14508f inset !important;
        -webkit-text-fill-color: #f7fcff !important;
    }
    [data-testid="stTextInput"] [data-baseweb="input"]:focus-within,
    [data-testid="stNumberInput"] [data-baseweb="input"]:focus-within,
    [data-testid="stDateInput"] [data-baseweb="input"]:focus-within,
    [data-testid="stTextArea"] [data-baseweb="textarea"]:focus-within,
    [data-testid="stSelectbox"] [data-baseweb="select"] > div:focus-within {
        border-color: #00f2fe !important;
        box-shadow: 0 0 18px rgba(0, 242, 254, 0.62) !important;
    }
    [data-testid="stMultiSelect"] [data-baseweb="select"] > div:focus-within {
        border-color: #3b82f6 !important;
        box-shadow: none !important;
    }
    [data-testid="stSelectbox"] [data-baseweb="select"] span,
    [data-testid="stSelectbox"] [data-baseweb="select"] div {
        color: #f7fcff !important;
    }
    [data-testid="stMultiSelect"] [data-baseweb="select"] span,
    [data-testid="stMultiSelect"] [data-baseweb="select"] div {
        color: #f8fafc !important;
    }
    [data-testid="stMultiSelect"] [data-baseweb="tag"],
    [data-testid="stMultiSelect"] span[data-baseweb="tag"],
    span[data-baseweb="tag"],
    [data-baseweb="tag"] {
        background: #102a43 !important;
        background-color: #102a43 !important;
        background-image: none !important;
        color: #f8fafc !important;
        border: 1px solid #3b82f6 !important;
        box-shadow: none !important;
        text-shadow: none !important;
        font-weight: 700 !important;
        height: auto !important;
        min-height: 28px !important;
        white-space: normal !important;
        line-height: 1.6 !important;
        max-width: 100% !important;
        border-radius: 8px !important;
        padding: 6px 12px !important;
        margin: 4px 0 !important;
    }
    [data-testid="stMultiSelect"] [data-baseweb="tag"] span,
    [data-testid="stMultiSelect"] span[data-baseweb="tag"] span,
    span[data-baseweb="tag"] span,
    [data-baseweb="tag"] span {
        background: transparent !important;
        background-color: transparent !important;
        color: #f8fafc !important;
        -webkit-text-fill-color: #f8fafc !important;
        border: none !important;
        box-shadow: none !important;
        text-shadow: none !important;
        font-weight: 700 !important;
        font-size: 14.5px !important;
        white-space: normal !important;
        line-height: 1.6 !important;
    }
    [data-testid="stMultiSelect"] [data-baseweb="tag"] svg,
    [data-testid="stMultiSelect"] span[data-baseweb="tag"] svg,
    span[data-baseweb="tag"] svg,
    [data-baseweb="tag"] svg,
    [data-baseweb="tag"] [role="presentation"] {
        background: transparent !important;
        background-color: transparent !important;
        color: #93c5fd !important;
        fill: #93c5fd !important;
        border: none !important;
        box-shadow: none !important;
    }
    [data-testid="stMultiSelect"] [data-baseweb="tag"]:hover svg,
    [data-baseweb="tag"]:hover svg,
    [data-baseweb="tag"] svg:hover,
    [data-baseweb="tag"] [role="presentation"]:hover {
        color: #f87171 !important;
        fill: #f87171 !important;
    }
    [data-testid="stSelectbox"] svg,
    [data-testid="stDateInput"] svg,
    [data-testid="stNumberInput"] svg {
        fill: #67e8f9 !important;
    }
    [data-testid="stMultiSelect"] svg {
        fill: #93c5fd !important;
    }
    [data-testid="stNumberInput"] button {
        background: #1d6ec4 !important;
        color: #f7fcff !important;
        border: 1px solid #7ad7ff !important;
    }
    [data-baseweb="popover"],
    [data-baseweb="menu"],
    [data-baseweb="calendar"],
    [data-baseweb="datepicker"],
    ul[role="listbox"],
    [data-baseweb="popover"] ul {
        background: #0a1929 !important;
        color: #f8fafc !important;
        border: 1px solid #1e4976 !important;
        border-radius: 10px !important;
        box-shadow: none !important;
    }
    [data-baseweb="popover"] li,
    [role="option"],
    li[role="option"] {
        background: #0a1929 !important;
        color: #f8fafc !important;
        -webkit-text-fill-color: #f8fafc !important;
    }
    [data-baseweb="popover"] li *,
    [role="option"] *,
    li[role="option"] * {
        color: #f8fafc !important;
        -webkit-text-fill-color: #f8fafc !important;
    }
    [data-baseweb="popover"] li:hover,
    [role="option"]:hover,
    [role="option"][aria-selected="true"],
    li[role="option"]:hover,
    li[role="option"][aria-selected="true"] {
        background: #163a5f !important;
        color: #f8fafc !important;
        -webkit-text-fill-color: #f8fafc !important;
    }
    [data-baseweb="popover"] li:hover *,
    [role="option"]:hover *,
    [role="option"][aria-selected="true"] *,
    li[role="option"]:hover *,
    li[role="option"][aria-selected="true"] * {
        color: #f8fafc !important;
        -webkit-text-fill-color: #f8fafc !important;
    }
    [data-testid="stRadioOption"],
    [data-testid="stRadio"] [role="radiogroup"] label,
    [data-testid="stCheckbox"] label {
        background: #0f293a !important;
        border: 1px solid #38bdf8 !important;
        border-radius: 10px !important;
        padding: 6px 12px !important;
        color: #ffffff !important;
    }
    [data-testid="stRadio"] [role="radiogroup"] label *,
    [data-testid="stCheckbox"] label * {
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
    }
    /* الخيار النشط في الراديو/الاختيار */
    [data-testid="stRadioOption"]:has(input:checked),
    [data-testid="stRadio"] label:has(input:checked),
    [data-testid="stCheckbox"] label:has(input:checked),
    [data-testid="stRadio"] [aria-checked="true"],
    [data-testid="stCheckbox"] [aria-checked="true"] {
        background: #0e7490 !important;
        border: 2px solid #38bdf8 !important;
        color: #ffffff !important;
        font-weight: 800 !important;
    }
    [data-testid="stRadio"] label:has(input:checked) *,
    [data-testid="stCheckbox"] label:has(input:checked) *,
    [data-testid="stRadioOption"]:has(input:checked) * {
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
        font-weight: 800 !important;
    }
    [data-testid="stFileUploaderDropzone"] {
        background: rgba(10, 28, 52, 0.85) !important;
        border: 1.5px dashed rgba(56, 189, 248, 0.65) !important;
        border-radius: 12px !important;
        padding: 14px 18px !important;
    }
    [data-testid="stFileUploaderDropzone"] span,
    [data-testid="stFileUploaderDropzone"] small,
    [data-testid="stFileUploaderDropzone"] div {
        color: #e0f2fe !important;
    }
    [data-testid="stFileUploaderDropzone"] button {
        background: linear-gradient(135deg, #0f766e 0%, #0369a1 100%) !important;
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
        font-weight: 800 !important;
        border: 1.5px solid #2dd4bf !important;
        text-shadow: 0 1px 2px rgba(0,0,0,0.45) !important;
    }
    [data-testid="stSlider"] [role="slider"] {
        background: #00f2fe !important;
        box-shadow: 0 0 10px rgba(0, 242, 254, 0.8) !important;
    }
    .stTabs [data-baseweb="tab-list"],
    .stTabs [role="tablist"] {
        gap: 8px;
        background: transparent;
        flex-wrap: wrap !important;
        overflow: visible !important;
    }
    .stTabs [data-baseweb="tab"],
    .stTabs [data-testid="stTab"] {
        background: #12263f !important;
        color: #d6f4ff !important;
        border-radius: 10px !important;
        padding: 10px 16px;
        font-weight: 500 !important;
        border: 1px solid rgba(0, 242, 254, 0.45) !important;
        box-shadow: 0 0 10px rgba(79, 172, 254, 0.28);
    }
    .stTabs [data-testid="stTab"]:hover {
        background: #1d4f86 !important;
        color: #ffffff !important;
        box-shadow: 0 0 18px rgba(0, 242, 254, 0.7);
    }
    .stTabs [data-testid="stTab"]:hover {
        
    }
    .stTabs [aria-selected="true"],
    .stTabs [data-testid="stTab"][aria-selected="true"] {
        background: #0e7490 !important;
        color: #ffffff !important;
        font-weight: 800 !important;
        border: 2px solid #38bdf8 !important;
        box-shadow: 0 0 14px rgba(56, 189, 248, 0.45);
    }
    .stTabs [aria-selected="true"] p,
    .stTabs [aria-selected="true"] span,
    .stTabs [aria-selected="true"] div {
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
        font-weight: 800 !important;
    }
    .stTabs [data-testid="stTab"]:not([aria-selected="true"]):hover p,
    .stTabs [data-testid="stTab"]:not([aria-selected="true"]):hover span {
        color: #ffffff !important;
        font-weight: 700 !important;
    }
    .stTabs [data-testid="stTab"]:not([aria-selected="true"]) p,
    .stTabs [data-testid="stTab"]:not([aria-selected="true"]) span,
    .stTabs [data-testid="stTab"]:not([aria-selected="true"]) div {
        color: #d6f4ff !important;
        font-weight: 500 !important;
    }
    .stTabs [data-baseweb="tab-highlight"] { background-color: #0e7490 !important; }
    .stTabs [data-baseweb="tab-border"] { background-color: rgba(79, 172, 254, 0.35) !important; }
    /* أزرار رئيسية: تدرج تركوازي/زمردي داكن + نص أبيض */
    div.stButton > button[kind="primary"],
    div.stDownloadButton > button[kind="primary"],
    [data-testid="stBaseButton-primary"],
    [data-testid="stBaseButton-primaryFormSubmit"],
    button[kind="primary"],
    button[data-testid="stBaseButton-primary"] {
        background: linear-gradient(135deg, #0f766e 0%, #0369a1 100%) !important;
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
        border: 1.5px solid #2dd4bf !important;
        border-radius: 10px !important;
        font-weight: 800 !important;
        font-size: 15px !important;
        font-family: 'Tajawal', sans-serif !important;
        text-shadow: 0 1px 2px rgba(0,0,0,0.45) !important;
        box-shadow: 0 4px 14px rgba(15, 118, 110, 0.35);
        transition: transform 0.2s ease, box-shadow 0.2s ease, filter 0.2s ease;
    }
    /* أزرار ثانوية: كحلي داكن */
    div.stButton > button:not([kind="primary"]),
    div.stDownloadButton > button:not([kind="primary"]),
    [data-testid="stBaseButton-secondary"],
    [data-testid="stBaseButton-secondaryFormSubmit"],
    button[kind="secondary"],
    button[data-testid="stBaseButton-secondary"] {
        background: #0f293a !important;
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
        border: 1px solid #38bdf8 !important;
        border-radius: 10px !important;
        font-weight: 800 !important;
        font-size: 15px !important;
        font-family: 'Tajawal', sans-serif !important;
        text-shadow: 0 1px 2px rgba(0,0,0,0.45) !important;
        box-shadow: 0 2px 10px rgba(15, 41, 58, 0.45);
        transition: transform 0.2s ease, box-shadow 0.2s ease, filter 0.2s ease;
    }
    div.stButton > button:hover,
    div.stDownloadButton > button:hover,
    [data-testid="stBaseButton-secondary"]:hover,
    [data-testid="stBaseButton-primary"]:hover,
    [data-testid="stBaseButton-primaryFormSubmit"]:hover,
    [data-testid="stBaseButton-secondaryFormSubmit"]:hover {
        filter: brightness(1.08);
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
        box-shadow: 0 0 18px rgba(45, 212, 191, 0.45);
    }
    div.stButton > button p,
    div.stDownloadButton > button p,
    div.stButton > button span,
    div.stDownloadButton > button span,
    div.stButton > button div,
    div.stDownloadButton > button div,
    [data-testid="stBaseButton-secondary"] p,
    [data-testid="stBaseButton-primary"] p,
    [data-testid="stBaseButton-secondary"] span,
    [data-testid="stBaseButton-primary"] span,
    [data-testid="stBaseButton-secondary"] div,
    [data-testid="stBaseButton-primary"] div,
    [data-testid="stBaseButton-primaryFormSubmit"] p,
    [data-testid="stBaseButton-primaryFormSubmit"] span,
    [data-testid="stBaseButton-secondaryFormSubmit"] p,
    [data-testid="stBaseButton-secondaryFormSubmit"] span {
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
        font-weight: 800 !important;
        font-size: 15px !important;
        text-shadow: 0 1px 2px rgba(0,0,0,0.45) !important;
    }
    /* أزرار معطّلة */
    div.stButton > button:disabled,
    div.stDownloadButton > button:disabled,
    button:disabled,
    [data-testid="stBaseButton-primary"]:disabled,
    [data-testid="stBaseButton-secondary"]:disabled {
        background: #1e293b !important;
        color: #cbd5e1 !important;
        -webkit-text-fill-color: #cbd5e1 !important;
        border: 1px solid #475569 !important;
        box-shadow: none !important;
        opacity: 1 !important;
    }
    div.stButton > button:disabled p,
    div.stButton > button:disabled span,
    div.stButton > button:disabled div,
    button:disabled p,
    button:disabled span,
    button:disabled div {
        color: #cbd5e1 !important;
        -webkit-text-fill-color: #cbd5e1 !important;
        text-shadow: none !important;
    }
    iframe[title="st.iframe"] {
        background: #0d2137 !important;
        border-radius: 14px;
        border: 1px solid rgba(0, 242, 254, 0.35) !important;
    }
    @media screen and (max-width: 768px) {
        html, body,
        [data-testid="stAppViewContainer"],
        [data-testid="stMain"],
        .main,
        .block-container,
        .main .block-container {
            margin-left: 0 !important;
            margin-right: 0 !important;
            left: 0 !important;
            right: 0 !important;
            width: 100% !important;
            max-width: 100% !important;
            transform: none !important;
            overflow-x: hidden !important;
            box-sizing: border-box !important;
        }
        .main .block-container {
            padding-left: 0.5rem !important;
            padding-right: 0.5rem !important;
            padding-top: 2rem !important;
        }
        iframe {
            width: 100% !important;
            max-width: 100% !important;
            box-sizing: border-box !important;
        }
        .stTabs [data-baseweb="tab-list"],
        .stTabs [role="tablist"] {
            flex-wrap: wrap !important;
        }
        h1 { font-size: 1.3rem !important; }
        h2 { font-size: 1.1rem !important; }
        h3 { font-size: 1rem !important; }
    }
    /* طباعة A4 محصورة داخل HTML التقرير المستقل — ليست في واجهة Streamlit */
    .officer-role-card { background: rgba(8, 25, 48, 0.75); border: 1px solid rgba(56, 189, 248, 0.35); border-right: 3.5px solid #38bdf8; border-radius: 10px; padding: 8px 10px 4px 10px; margin: 10px 0 6px 0; }
    .officer-role-title { font-size: 13px; font-weight: 800; color: #7dd3fc; margin-bottom: 4px; }
    div[data-testid="stPopover"] > button p { font-size: 13px !important; white-space: nowrap !important; overflow: visible !important; }
    .st-key-officer_role_mubasher,
    .st-key-officer_role_supervisor,
    .st-key-officer_role_manager {
        background: rgba(8, 25, 48, 0.75);
        border: 1px solid rgba(56, 189, 248, 0.35);
        border-right: 3.5px solid #38bdf8;
        border-radius: 10px;
        padding: 8px 10px 4px 10px;
        margin: 10px 0 6px 0;
    }
    .st-key-officer_role_mubasher .officer-role-card,
    .st-key-officer_role_supervisor .officer-role-card,
    .st-key-officer_role_manager .officer-role-card {
        background: transparent;
        border: none;
        padding: 0;
        margin: 0;
    }

</style>
""", unsafe_allow_html=True)
init_and_load_state()
init_and_restore_page1_state()
_apply_pending_archive_actions()
_maybe_seed_araq_accident_once()
_maybe_apply_araq_speed_rule()
_hold_tab_fields_across_pages()
# === BAYYINAH_SCREEN_POLISH_V1_START ===
def inject_bayyinah_screen_polish_v1() -> None:
    """????? ?????? ????? ?????? ??????? ??? (@media screen) ??? ?????? ?? @media print ?? ????? A4."""
    st.markdown(
        """
<style id="bayyinah-screen-polish-v1">
@media screen {
  html, body, .stApp, [data-testid="stAppViewContainer"], [data-testid="stMain"] {
    background: #f4f7fb !important;
    color: #0f172a !important;
  }
  section[data-testid="stSidebar"] {
    background: #ffffff !important;
    border-left: 1px solid #dbe3ee !important;
    box-shadow: -4px 0 20px rgba(15, 23, 42, 0.08) !important;
  }
  .glow-container, [class*="st-key-glow"] {
    background: #f8fafc !important;
    border: 1px solid #dbe3ee !important;
    border-radius: 14px !important;
    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04) !important;
  }
  /* ?????? ?????? ?????? */
  [data-testid="stHorizontalBlock"]:has(.bayyinah-cmd-bar) {
    align-items: center !important;
  }
  html body .bayyinah-cmd-bar {
    background: linear-gradient(180deg, #ffffff 0%, #f8fafc 100%) !important;
    border: 1.5px solid #dbe3ee !important;
    border-right: 5px solid #155e95 !important;
    border-radius: 14px !important;
    padding: 10px 16px !important;
    margin-bottom: 0 !important;
    box-shadow: 0 3px 12px rgba(15, 23, 42, 0.05) !important;
    flex-direction: row !important;
    flex-wrap: wrap !important;
    align-items: center !important;
    justify-content: space-between !important;
    gap: 8px 12px !important;
  }
  html body .bayyinah-cmd-bar .bayyinah-cmd-title,
  html body .bayyinah-cmd-bar .bayyinah-status-pill {
    width: auto !important;
  }
  html body div#root :is(.st-key-_top_cmd_save, .st-key-_top_cmd_print_build, .st-key-_top_cmd_reset) button {
    min-height: 48px !important;
    border-radius: 12px !important;
    font-weight: 800 !important;
  }
  html body div#root .st-key-_top_cmd_save button {
    background: linear-gradient(135deg, #155e95 0%, #0f4c81 100%) !important;
    border: 1.5px solid #0f4c81 !important;
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
    box-shadow: 0 3px 10px rgba(21, 94, 149, 0.2) !important;
  }
  html body div#root .st-key-_top_cmd_save button * {
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
  }
  html body div#root .st-key-_top_cmd_reset button {
    background: #fffbeb !important;
    border: 1.5px solid #fcd34d !important;
    color: #92400e !important;
    -webkit-text-fill-color: #92400e !important;
  }
  html body div#root .st-key-_top_cmd_reset button * {
    color: #92400e !important;
    -webkit-text-fill-color: #92400e !important;
  }
  /* ???? ????? ??????? ???????  Segmented Step Bar */
  html body .st-key-active_tab [role="radiogroup"] {
    display: grid !important;
    grid-template-columns: repeat(4, minmax(0, 1fr)) !important;
    gap: 8px !important;
    width: 100% !important;
    background: #ffffff !important;
    border: 1.5px solid #dbe3ee !important;
    border-radius: 14px !important;
    padding: 6px !important;
    margin: 6px 0 12px 0 !important;
    box-shadow: 0 2px 10px rgba(15, 23, 42, 0.04) !important;
  }
  @media (max-width: 960px) {
    html body .st-key-active_tab [role="radiogroup"] {
      grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
    }
  }
  html body .st-key-active_tab [role="radiogroup"] label {
    width: 100% !important;
    min-height: 46px !important;
    justify-content: center !important;
    text-align: center !important;
    background: #f8fafc !important;
    border: 1.5px solid #e2e8f0 !important;
    border-radius: 10px !important;
    padding: 8px 10px !important;
    transition: all 0.14s ease !important;
  }
  html body .st-key-active_tab [role="radiogroup"] label:hover {
    border-color: #155e95 !important;
    background: #f0f7ff !important;
  }
  html body .st-key-active_tab [role="radiogroup"] label:has(input:checked) {
    background: linear-gradient(135deg, #155e95 0%, #0f4c81 100%) !important;
    border-color: #0f4c81 !important;
    box-shadow: 0 4px 12px rgba(21, 94, 149, 0.22) !important;
  }
  /* ??????? ??????? ???? ???? ????? ??????? */
  html body [data-testid="stExpander"] {
    background: #ffffff !important;
    border: 1.5px solid #dbe3ee !important;
    border-right: 4px solid #155e95 !important;
    border-radius: 13px !important;
    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.03) !important;
    overflow: hidden !important;
  }
  html body [data-testid="stExpander"] summary {
    background: #f8fafc !important;
    padding: 10px 14px !important;
  }
  html body [data-testid="stExpander"] summary :is(p, span, svg) {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
    fill: #155e95 !important;
    font-weight: 800 !important;
  }
  html body .st-key-bayyinah_arch_outer .st-key-bayyinah_archive_panel {
    border: none !important;
    padding: 4px 2px 6px !important;
    margin: 0 !important;
    box-shadow: none !important;
  }
  html body .st-key-bayyinah_arch_maint_box [data-testid="stExpander"] {
    background: #f8fafc !important;
    border: 1px dashed #cbd5e1 !important;
    border-right: 4px solid #64748b !important;
    box-shadow: none !important;
    margin-top: 10px !important;
  }
  html body .st-key-bayyinah_arch_maint_box [data-testid="stExpander"] summary :is(p, span, svg) {
    color: #475569 !important;
    -webkit-text-fill-color: #475569 !important;
    fill: #64748b !important;
    font-size: 13.5px !important;
  }
  /* ???????? ??????? ?????? ????? ????????? */
  [data-testid="stMainBlockContainer"] [data-testid="stHeading"] :is(h2, h3) {
    border-right: 4px solid #155e95 !important;
    padding-right: 10px !important;
  }
  :is([data-baseweb="input"], [data-baseweb="textarea"], [data-baseweb="select"] > div) {
    border-radius: 10px !important;
  }
  :is([data-baseweb="input"], [data-baseweb="textarea"], [data-baseweb="select"] > div):focus-within {
    border-color: #155e95 !important;
    box-shadow: 0 0 0 3px rgba(21, 94, 149, 0.12) !important;
  }
  html body div#root :is(.st-key-_bayyinah_archive_delete_btn, .st-key-_remove_aerial_sketch, .st-key-_dept_logout_btn) button {
    background: #fff5f5 !important;
    border: 1.5px solid #fecaca !important;
    color: #991b1b !important;
    -webkit-text-fill-color: #991b1b !important;
  }
  html body div#root :is(.st-key-_bayyinah_archive_delete_btn, .st-key-_remove_aerial_sketch, .st-key-_dept_logout_btn) button * {
    color: #991b1b !important;
    -webkit-text-fill-color: #991b1b !important;
  }
}
</style>
""",
        unsafe_allow_html=True,
    )
# === BAYYINAH_SCREEN_POLISH_V1_END ===

inject_bayyinah_blue_styles()
inject_bayyinah_screen_polish_v1()
if 'parties' not in st.session_state:
    st.session_state.parties = _clone_page1_value(st.session_state.get("p1_parties_records") or _blank_parties())
if 'vehicles' not in st.session_state:
    st.session_state.vehicles = _clone_page1_value(st.session_state.get("p1_vehicles_records") or _blank_vehicles())
try:
    apply_page1_editor_deltas_to_session(write_disk=False)
except Exception:
    pass
with st.sidebar:
    render_department_sidebar_badge()
    if _bayyinah_logo_ready():
        try:
            st.image(str(_bayyinah_logo_path), width=148, alt="شعار بينة")
        except OSError:
            pass
    st.markdown("### بَيِّنَةُ الذكي للحوادث")
    (
        dept_region,
        dept_branch,
        officer_1_name,
        officer_1_rank,
        officer_2_name,
        officer_2_rank,
        manager_name,
        manager_rank,
    ) = render_persistent_sidebar_settings()
    render_bayyinah_install_sidebar()
    render_department_logout_control()
header_slot = st.container()
if "active_tab" not in st.session_state:
    st.session_state.active_tab = MAIN_TAB_OPTIONS[0]
if st.session_state.get("active_tab") not in MAIN_TAB_OPTIONS:
    st.session_state.active_tab = MAIN_TAB_OPTIONS[0]
# قيم افتراضية آمنة لحقول A4 قبل أي تبويب (لا تعتمد على متغيرات محلية)
for _a4_key, _a4_default in (
    ("accident_nature", DEFAULT_REPORT_STATE.get("accident_nature", "")),
    ("rights_status", DEFAULT_REPORT_STATE.get("rights_status", "")),
    ("accident_results", ""),
    ("technical_description", ""),
    ("p1_reasons", DEFAULT_REPORT_STATE.get("p1_reasons", "")),
    ("p2_reasons", DEFAULT_REPORT_STATE.get("p2_reasons", "")),
    ("p1_title_input", DEFAULT_REPORT_STATE.get("p1_title_input", "قائد المركبة الأولى")),
    ("p2_role_select", DEFAULT_REPORT_STATE.get("p2_role_select", "قائد المركبة الثانية")),
    ("p2_custom_title", DEFAULT_REPORT_STATE.get("p2_custom_title", "")),
    ("p2_title", DEFAULT_REPORT_STATE.get("p2_role_select", "قائد المركبة الثانية")),
    ("actions_taken_editor", ""),
    ("liability_html", ""),
    ("p1_ratio", 100),
    ("p2_ratio", 0),
    ("criminal_participating_agency", ""),
    ("criminal_escaped_vehicles", ""),
    ("criminal_shots_fired", "لا"),
    ("criminal_contraband_found", "لم يتم العثور على ممنوعات"),
):
    if _a4_key not in st.session_state:
        st.session_state[_a4_key] = _a4_default
# حقن ظل التبويب3 فوق الافتراضات الفارغة في كل دورة
try:
    reinject_permanent_form_data()
except Exception:
    pass
if "parties" not in st.session_state:
    st.session_state.parties = _blank_parties()
if "vehicles" not in st.session_state:
    st.session_state.vehicles = _blank_vehicles()
st.markdown(
    """
    <style>
    div[data-testid="stRadio"][aria-label="active_tab"] > div,
    div[data-testid="stRadio"]:has(> label) {
        gap: 0.35rem !important;
    }
    div[role="radiogroup"] label[data-baseweb="radio"] {
        background: #0f293a !important;
        border: 1px solid #38bdf8 !important;
        border-radius: 10px !important;
        padding: 8px 12px !important;
        box-shadow: 0 0 10px rgba(15, 41, 58, 0.35) !important;
        color: #ffffff !important;
        font-weight: 800 !important;
    }
    div[role="radiogroup"] label[data-baseweb="radio"] *,
    div[role="radiogroup"] label[data-baseweb="radio"] p,
    div[role="radiogroup"] label[data-baseweb="radio"] span {
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
        font-weight: 800 !important;
    }
    div[role="radiogroup"] label[data-baseweb="radio"]:has(input:checked) {
        border: 2px solid #38bdf8 !important;
        box-shadow: 0 0 16px rgba(56, 189, 248, 0.45) !important;
        background: #0e7490 !important;
        color: #ffffff !important;
        font-weight: 800 !important;
    }
    div[role="radiogroup"] label[data-baseweb="radio"]:has(input:checked) *,
    div[role="radiogroup"] label[data-baseweb="radio"]:has(input:checked) p,
    div[role="radiogroup"] label[data-baseweb="radio"]:has(input:checked) span {
        color: #ffffff !important;
        -webkit-text-fill-color: #ffffff !important;
        font-weight: 800 !important;
    }
    
</style>
    """,
    unsafe_allow_html=True,
)
def _on_active_tab_change():
    # تفريغ في الذاكرة فقط — بلا كتابة قرص/شبكة حتى يفتح التبويب من أول ضغطة
    try:
        _flush_page1_editors_to_session()
    except Exception:
        pass
    try:
        ensure_core_accident_fields_from_vault()
        sync_page1_to_vault(
            write_disk=False,
            allow_blank_overwrite=False,
        )
    except Exception:
        pass
    try:
        _sync_actions_widget_into_final(lock_if_changed=True)
    except Exception:
        pass
    # ظل التبويب3 في الجلسة فقط (بدون JSON على القرص)
    try:
        shadow = dict(st.session_state.get("_PERMANENT_FORM_DATA_") or {})
        for key in TAB3_PERMANENT_KEYS:
            if key in st.session_state:
                shadow[key] = _clone_form_value(st.session_state.get(key))
        shadow["_synced_reason"] = "tab_change_memory"
        st.session_state["_PERMANENT_FORM_DATA_"] = shadow
    except Exception:
        pass

st.radio(
    "أقسام التقرير",
    options=MAIN_TAB_OPTIONS,
    horizontal=True,
    key="active_tab",
    label_visibility="collapsed",
    on_change=_on_active_tab_change,
)
if st.session_state.active_tab == MAIN_TAB_OPTIONS[0]:
    st.subheader("معلومات الحادث الأساسية")
    _acc_type_options = ["تصادم مركبتين", "دهس مشاة", "انقلاب", "تصادم متعدد", "اصطدام بجسم ثابت"]
    _acc_weather_options = ["صحو", "غائم", "ممطر", "غبار / عوالق ترابية", "ضباب"]
    _loaded_page1_keys = set(st.session_state.get("_p1_loaded_keys") or [])
    if "hijri_date" not in st.session_state:
        st.session_state.hijri_date = str(st.session_state.get("p1_acc_date") or "")
    if st.session_state.get("acc_date_override"):
        st.session_state.hijri_date = st.session_state.pop("acc_date_override")
        st.session_state.pop("hijri_date_manual_in", None)
        st.session_state.p1_acc_date = st.session_state.hijri_date
    if st.session_state.get("acc_loc_override"):
        _loc_ov = st.session_state.pop("acc_loc_override")
        st.session_state[SAVED_ACC_LOCATION] = _loc_ov
        if "p1_acc_location" not in st.session_state:
            st.session_state.p1_acc_location = _loc_ov
    elif st.session_state.get("acc_loc_value") and _is_blank_p1_value(st.session_state.get(SAVED_ACC_LOCATION)):
        st.session_state[SAVED_ACC_LOCATION] = st.session_state.get("acc_loc_value")
        if "p1_acc_location" not in st.session_state:
            st.session_state.p1_acc_location = st.session_state.get("acc_loc_value")
    # أعد حقن رقم/موقع/سبب إلى saved_acc_* وازرع الودجت بـ setdefault فقط
    ensure_core_accident_fields_from_vault()
    for _wk, _sk in WIDGET_TO_SAVED_ACC.items():
        if _wk not in st.session_state and not _is_blank_p1_value(st.session_state.get(_sk)):
            st.session_state[_wk] = st.session_state.get(_sk)
    if st.session_state.get("p1_acc_type_choice") not in _acc_type_options:
        saved_type = st.session_state.get("p1_acc_type")
        if "p1_acc_type" in _loaded_page1_keys and saved_type in _acc_type_options:
            st.session_state.p1_acc_type_choice = saved_type
        else:
            st.session_state.pop("p1_acc_type_choice", None)
    if st.session_state.get("p1_acc_weather_choice") not in _acc_weather_options:
        saved_weather = st.session_state.get("p1_acc_weather")
        if "p1_acc_weather" in _loaded_page1_keys and saved_weather in _acc_weather_options:
            st.session_state.p1_acc_weather_choice = saved_weather
        else:
            st.session_state.pop("p1_acc_weather_choice", None)
    # منتقيات الوقت والتاريخ + رقم/موقع/سبب خارج النموذج حتى تُحفظ فوراً ولا تُفقد بالتنقل
    picker_c1, picker_c2 = st.columns(2, gap="medium")
    with picker_c1:
        accident_time = render_smart_time_picker(state_key="p1_acc_time", label="الوقت")
        acc_time = accident_time
    with picker_c2:
        accident_date = render_luxury_hijri_picker(state_key="hijri_date", label="تاريخ الحادث (هجري)")
        acc_date = accident_date
        if accident_date:
            st.session_state.p1_acc_date = accident_date
            st.session_state.hijri_manual_date = accident_date

    r1_c1, r1_c2, r1_c3 = st.columns(3, gap="medium")
    with r1_c1:
        acc_num = st.text_input(
            "رقم الحادث",
            key="p1_acc_number",
            on_change=_on_core_accident_field_change,
        )
    with r1_c2:
        acc_type = st.selectbox(
            "نوع الحادث",
            _acc_type_options,
            index=None,
            placeholder="اختر نوع الحادث",
            key="p1_acc_type_choice",
        ) or ""
    with r1_c3:
        acc_injuries = st.number_input("عدد الإصابات", min_value=0, key="p1_acc_injuries")
    r2_c1, r2_c2, r2_c3 = st.columns(3, gap="medium")
    with r2_c1:
        acc_loc = st.text_input(
            "موقع الحادث",
            key="p1_acc_location",
            on_change=_on_core_accident_field_change,
        )
    with r2_c2:
        acc_weather = st.selectbox(
            "الطقس",
            _acc_weather_options,
            index=None,
            placeholder="اختر الطقس",
            key="p1_acc_weather_choice",
        ) or ""
    with r2_c3:
        acc_deaths = st.number_input("عدد الوفيات", min_value=0, key="p1_acc_deaths")
    acc_cause = st.text_input(
        "سبب الحادث الرئيسي (المختصر)",
        key="p1_acc_cause",
        on_change=_on_core_accident_field_change,
    )
    # مزامنة فورية للخزنة دون طمس القيم بنص فارغ
    sync_page1_to_vault(
        extra_keys=list(PAGE1_EXTRA_SYNC_KEYS),
        write_disk=True,
        allow_blank_overwrite=False,
    )

    _party_columns = list(_PARTY_TABLE_COLUMNS)
    _vehicle_columns = list(_VEHICLE_TABLE_COLUMNS)
    _normalized_parties, _qual_changed = _normalize_party_qualification_rows(st.session_state.get("parties"))
    st.session_state.parties = _normalized_parties
    _saved_party_records, _saved_qual_changed = _normalize_party_qualification_rows(st.session_state.get("p1_parties_records"))
    if _saved_qual_changed:
        st.session_state.p1_parties_records = _saved_party_records
    _editor_parties = st.session_state.get("p1_parties_editor")
    if isinstance(_editor_parties, pd.DataFrame) and not _editor_parties.empty:
        _editor_clean, _editor_changed = _normalize_party_qualification_rows(_frame_records(_editor_parties))
        if _editor_changed or _qual_changed or _saved_qual_changed:
            st.session_state.p1_parties_editor = pd.DataFrame(_editor_clean)
    elif _qual_changed or _saved_qual_changed:
        st.session_state.pop("p1_parties_editor", None)
    parties_df_seed = fill_smart_table_defaults(pd.DataFrame(st.session_state.parties), PARTY_SMART_DEFAULTS)
    if not parties_df_seed.empty:
        _seed_rows, _ = _normalize_party_qualification_rows(_frame_records(parties_df_seed))
        parties_df_seed = pd.DataFrame(_seed_rows)
    parties_df_seed = _prepare_party_editor_frame(parties_df_seed)
    if isinstance(st.session_state.get("p1_parties_editor"), pd.DataFrame):
        _ed = fill_smart_table_defaults(st.session_state.p1_parties_editor, PARTY_SMART_DEFAULTS)
        _ed_rows, _ = _normalize_party_qualification_rows(_frame_records(_ed) if not _ed.empty else [])
        st.session_state.p1_parties_editor = _prepare_party_editor_frame(_ed_rows if _ed_rows else _ed)
    # صفوف المركبات للسائقين فقط (استبعاد مشاة/راكب/مرافق + احترام الحذف اليدوي)
    _party_rows_for_veh = _normalize_party_labels_list(st.session_state.get("parties") or [])
    st.session_state.parties = _party_rows_for_veh
    _prune_deleted_vehicle_labels(_party_rows_for_veh)
    _aligned_vehicles = _align_vehicles_to_non_pedestrian_parties(
        _party_rows_for_veh,
        st.session_state.get("vehicles") or [],
        respect_deletions=True,
    )
    st.session_state.vehicles = _aligned_vehicles
    st.session_state["_rendered_vehicle_labels"] = [
        _canonical_party_label(v.get("الطرف"))
        for v in _aligned_vehicles
        if isinstance(v, dict) and _clean_party_text(v.get("الطرف"))
    ]
    for _veh_fix in _aligned_vehicles:
        if isinstance(_veh_fix, dict):
            _veh_fix["ملكية المركبة"] = _normalize_vehicle_ownership(_veh_fix.get("ملكية المركبة"))
    _aligned_vehicles = _normalize_vehicle_serial_rows(_aligned_vehicles)
    st.session_state.vehicles = _aligned_vehicles
    vehicles_source = fill_smart_table_defaults(pd.DataFrame(_aligned_vehicles), VEHICLE_SMART_DEFAULTS)
    if isinstance(vehicles_source, pd.DataFrame) and "ملكية المركبة" not in vehicles_source.columns and not vehicles_source.empty:
        vehicles_source["ملكية المركبة"] = OWNERSHIP_DRIVER_IS_OWNER
    vehicles_source = _prepare_vehicle_editor_frame(vehicles_source)
    _veh_eligible_sig = tuple(
        sorted(
            _canonical_party_label(p.get("الطرف"))
            for p in _party_rows_for_veh
            if isinstance(p, dict)
            and _clean_party_text(p.get("الطرف"))
            and not _is_non_driver_role(p.get("المشاركة"))
            and _canonical_party_label(p.get("الطرف")) not in _get_deleted_vehicle_labels()
        )
    )
    _raw_veh_ed = st.session_state.get("p1_vehicles_editor")
    _incoming_veh_edits = isinstance(_raw_veh_ed, dict) and any(
        _raw_veh_ed.get(k) for k in ("edited_rows", "added_rows", "deleted_rows")
    )
    if st.session_state.get("_vehicles_eligible_sig") != _veh_eligible_sig:
        st.session_state["_vehicles_eligible_sig"] = _veh_eligible_sig
        if not _incoming_veh_edits:
            st.session_state.pop("p1_vehicles_editor", None)

    if st.session_state.pop("_p1_submit_saved_ok", False):
        st.toast("تم اعتماد وحفظ بيانات الحادث والأطراف والمركبات بنجاح", icon="✅")
    _queued_unqual_warn = st.session_state.pop("_p1_submit_unqual_warn", "")
    if _queued_unqual_warn:
        st.warning(_queued_unqual_warn)
    # زر سريع: طرف أول هارب / مركبة مجهولة (خارج النموذج لإعادة الرسم فوراً)
    if st.button(
        "تسجيل طرف أول هارب (مركبة مجهولة البيانات)",
        key="flee_unknown_party1_btn",
        width="stretch",
    ):
        st.session_state["_confirm_fleeing_party1"] = True
        st.rerun()
    st.caption("يملأ الطرف الأول ومركبته كسائق ومركبة مجهولين هاربين من موقع الحادث.")
    if render_action_confirm(
        "_confirm_fleeing_party1",
        "تسجيل الطرف الهارب يستبدل بيانات الطرف الأول ومركبته. هل تريد المتابعة؟",
        "تأكيد الطرف الهارب",
        "flee_unknown_party1_yes",
        "flee_unknown_party1_no",
    ):
        _apply_fleeing_unknown_fill(1)
        st.rerun()

    st.subheader("جدول معلومات أطراف الحادث")
    parties_df = st.data_editor(
        parties_df_seed,
        key="p1_parties_editor",
        num_rows="dynamic",
        width="stretch",
        on_change=_on_page1_tables_change,
        alt="جدول معلومات أطراف الحادث",
        column_order=[key for key, _label in reversed(_party_columns)],
        column_config={
            "الطرف": st.column_config.TextColumn("الأطراف"),
            "الاسم": st.column_config.TextColumn("الاسم"),
            "الهوية / الإقامة": st.column_config.TextColumn("الهوية / الإقامة"),
            "المشاركة": st.column_config.SelectboxColumn(
                "نوع المشاركة",
                options=["", "سائق", "راكب", "مرافق", "مشاة"],
            ),
            "الحالة": st.column_config.SelectboxColumn("الحالة الصحية", options=HEALTH_OPTIONS),
            "التأهيل": st.column_config.SelectboxColumn(
                "تأهيل للقيادة",
                options=QUALIFICATION_OPTIONS,
                default="مؤهل للقيادة",
                required=False,
            ),
        },
    )
    # شريط بطاقات فوري من قيم المحرر الحالية (قبل الاعتماد أيضاً)
    try:
        _live_party_rows = _frame_records(parties_df) if isinstance(parties_df, pd.DataFrame) else []
        _live_party_rows, _ = _normalize_party_qualification_rows(_live_party_rows)
        _render_party_role_cards(_live_party_rows)
    except Exception:
        pass
    st.divider()
    st.subheader("جدول معلومات المركبات")
    st.caption("أطراف المشاة والركاب لا يظهرون في جدول المركبات ولا في تلفيات المركبات بالتقرير.")
    vehicles_df = st.data_editor(
        vehicles_source,
        key="p1_vehicles_editor",
        num_rows="dynamic",
        width="stretch",
        on_change=_on_page1_tables_change,
        alt="جدول معلومات المركبات",
        column_order=[key for key, _label in reversed(_vehicle_columns)],
        column_config={
            "الطرف": st.column_config.TextColumn("الأطراف"),
            "نوع المركبة": st.column_config.TextColumn("نوع المركبة"),
            "رقم اللوحة": st.column_config.TextColumn("رقم اللوحة"),
            "الرقم التسلسلي": st.column_config.TextColumn("الرقم التسلسلي"),
            "نوع الترخيص": st.column_config.SelectboxColumn("نوع الترخيص", options=VEHICLE_REG_OPTIONS),
            "التأمين": st.column_config.SelectboxColumn("التأمين", options=VEHICLE_INS_OPTIONS),
            "ملكية المركبة": st.column_config.SelectboxColumn(
                "ملكية المركبة",
                options=OWNERSHIP_OPTIONS,
                default=OWNERSHIP_DRIVER_IS_OWNER,
                required=False,
            ),
        },
    )
    _picker_rows = _frame_records(parties_df) if isinstance(parties_df, pd.DataFrame) else list(st.session_state.get("parties") or [])
    _render_companion_vehicle_pickers(_picker_rows)
    _owner_vehicle_rows = _frame_records(vehicles_df) if isinstance(vehicles_df, pd.DataFrame) else list(st.session_state.get("vehicles") or [])
    _render_vehicle_owner_fields(_owner_vehicle_rows)
    _missing_adopt = []
    if not str(_read_core_accident_value("p1_acc_number") or st.session_state.get("p1_acc_number") or "").strip():
        _missing_adopt.append("رقم الحادث")
    if not str(st.session_state.get("hijri_date") or st.session_state.get("p1_acc_date") or "").strip():
        _missing_adopt.append("تاريخ الحادث")
    if not str(st.session_state.get("p1_acc_time") or "").strip():
        _missing_adopt.append("وقت الحادث")
    if not str(_read_core_accident_value("p1_acc_location") or st.session_state.get("p1_acc_location") or "").strip():
        _missing_adopt.append("موقع الحادث")
    if not str(st.session_state.get("p1_acc_type_choice") or st.session_state.get("p1_acc_type") or "").strip():
        _missing_adopt.append("نوع الحادث")
    if _missing_adopt:
        st.warning("قبل الاعتماد أكمل: " + "، ".join(_missing_adopt))
    page1_submitted = st.button("اعتماد بيانات الحادث والأطراف", key="p1_adopt_parties_btn", width="stretch")

    inject_rtl_tab_for_data_editors()
    _do_p1_submit_rerun = False
    if page1_submitted:
        raw_parties = _normalize_party_labels_list(_frame_records(parties_df))
        cleaned_parties, _ = _normalize_party_qualification_rows(raw_parties)
        cleaned_parties = _normalize_party_labels_list(cleaned_parties)
        _submitted_vehicles = _normalize_vehicle_serial_rows(_frame_records(vehicles_df))
        _delta_vehs = _extract_rows_from_editor_state(
            st.session_state.get("p1_vehicles_editor"),
            st.session_state.get("vehicles") or [],
        )
        if _delta_vehs is not None:
            _sub_cnt = sum(1 for r in _submitted_vehicles if isinstance(r, dict) and not _is_blank_vehicle_row(r))
            _del_cnt = sum(1 for r in _delta_vehs if isinstance(r, dict) and not _is_blank_vehicle_row(r))
            if _del_cnt > _sub_cnt:
                _submitted_vehicles = _delta_vehs
        _mark_missing_driver_vehicles_as_deleted(
            cleaned_parties,
            _submitted_vehicles,
            rendered_labels=list(st.session_state.get("_rendered_vehicle_labels") or []),
        )
        aligned_vehicles = _align_vehicles_to_non_pedestrian_parties(
            cleaned_parties,
            _submitted_vehicles,
            respect_deletions=True,
        )
        _ex_lbls = {_canonical_party_label(p.get("الطرف")) for p in cleaned_parties if isinstance(p, dict)}
        for _v in aligned_vehicles:
            if isinstance(_v, dict) and not _is_blank_vehicle_row(_v):
                _vl = _canonical_party_label(_v.get("الطرف"))
                if _vl and _vl not in _ex_lbls:
                    cleaned_parties.append(_sanitize_party_row({
                        "الطرف": _vl, "الاسم": "", "الهوية / الإقامة": "", "الهوية": "",
                        "المشاركة": "سائق", "الحالة": "سليم", "التأهيل": "مؤهل للقيادة",
                    }))
                    _ex_lbls.add(_vl)
        st.session_state.parties = cleaned_parties
        for _veh in aligned_vehicles:
            if isinstance(_veh, dict):
                _veh["ملكية المركبة"] = _normalize_vehicle_ownership(_veh.get("ملكية المركبة"))
        st.session_state.vehicles = aligned_vehicles
        try:
            _remember_vehicle_ownership_rows(aligned_vehicles)
        except Exception:
            pass
        try:
            _sync_expired_license_reasons()
        except Exception:
            pass
        try:
            _sync_insurance_8c_reasons()
        except Exception:
            pass
        st.session_state.p1_parties_records = _clone_page1_value(cleaned_parties)
        st.session_state.p1_vehicles_records = _clone_page1_value(aligned_vehicles)
        st.session_state["_vehicles_eligible_sig"] = tuple(
            sorted(
                _canonical_party_label(p.get("الطرف"))
                for p in cleaned_parties
                if isinstance(p, dict)
                and _clean_party_text(p.get("الطرف"))
                and not _is_non_driver_role(p.get("المشاركة"))
                and _canonical_party_label(p.get("الطرف")) not in _get_deleted_vehicle_labels()
            )
        )
        st.session_state.pop("p1_parties_editor", None)
        st.session_state.pop("p1_vehicles_editor", None)
        _unqual_drivers = _unqualified_driver_parties(cleaned_parties)
        if _unqual_drivers:
            _names = "، ".join((_p.get("الطرف") or _p.get("الاسم") or "سائق") for _p in _unqual_drivers)
            st.session_state["_p1_submit_unqual_warn"] = f"تنبيه رخصة قيادة: {_names} غير مؤهل للقيادة (السائقون فقط)."
        refresh_party_role_titles(parties=cleaned_parties, vehicles=st.session_state.vehicles, force=True)
        _mirror_page1_fields()
        parties_df = pd.DataFrame(cleaned_parties)
        vehicles_df = pd.DataFrame(aligned_vehicles)
        _do_p1_submit_rerun = True
    else:
        # الإبقاء على آخر اعتماد في الجلسة دون إعادة كتابة مع كل حرف
        parties_df = pd.DataFrame(st.session_state.get("parties") or [])
        vehicles_df = pd.DataFrame(st.session_state.get("vehicles") or [])
        acc_num = st.session_state.get("p1_acc_number", "")
        acc_type = st.session_state.get("p1_acc_type_choice") or st.session_state.get("p1_acc_type") or ""
        acc_injuries = st.session_state.get("p1_acc_injuries", 0)
        acc_loc = st.session_state.get("p1_acc_location", "")
        acc_weather = st.session_state.get("p1_acc_weather_choice") or st.session_state.get("p1_acc_weather") or ""
        acc_deaths = st.session_state.get("p1_acc_deaths", 0)
        acc_cause = st.session_state.get("p1_acc_cause", "")

    try:
        apply_page1_editor_deltas_to_session(write_disk=False)
    except Exception:
        pass
    try:
        # احفظ لقطة الجداول وخريطة الركاب في المسودة التلقائية قبل الاعتماد
        sync_page1_to_vault(
            extra_keys=list(PAGE1_EXTRA_SYNC_KEYS),
            write_disk=True,
            allow_blank_overwrite=False,
        )
    except Exception:
        pass

    if st.session_state.pop("_p1_save_requested", False):
        perform_manual_save(show_toast=True)
    _vehicle_rows = list(st.session_state.get("vehicles") or [])

    def _vehicle_type_at(index):
        slot_veh = _vehicle_for_liability_slot(int(index) + 1)
        if isinstance(slot_veh, dict) and slot_veh:
            return str(slot_veh.get("نوع المركبة") or "")
        if index < len(_vehicle_rows) and isinstance(_vehicle_rows[index], dict):
            return str(_vehicle_rows[index].get("نوع المركبة") or "")
        return ""

    refresh_party_role_titles(force=False)
    sync_cross_page_smart_links(
        injuries_count=int(st.session_state.get("p1_acc_injuries") or 0),
        deaths_count=int(st.session_state.get("p1_acc_deaths") or 0),
        veh1_type=_vehicle_type_at(0),
        veh2_type=_vehicle_type_at(1),
        p1_title_key="p1_title_input",
        sketch_leg1_key="legend_key_1",
        sketch_leg2_key="legend_key_2",
    )
    if _do_p1_submit_rerun:
        # _v3_auto_refresh_tab3_texts_ok
        try:
            if not _tab3_text_is_manual("accident_results"):
                _set_tab3_generated_text("accident_results", build_accident_results_text())
        except Exception:
            pass
        try:
            if not _tab3_text_is_manual("technical_description"):
                apply_full_accident_narrative(force=False)
        except Exception:
            pass
        if perform_manual_save(show_toast=False):
            st.session_state["_p1_submit_saved_ok"] = True
        else:
            sync_page1_to_vault(extra_keys=list(PAGE1_EXTRA_SYNC_KEYS), write_disk=True)
        st.rerun()
from traffic_law_db import (
    TRAFFIC_LAW_ARTICLES,
    TRAFFIC_LAW_BY_ID,
    TRAFFIC_STATUTORY_TEXTS,
    VIOLATION_TABLES,
    VIOLATION_BY_KEY,
    VIOLATION_STATUTE_LINKS,
    violation_text,
    LAW_UI_SECTIONS,
    articles_for_ui_section,
    law_ui_section_label,
    article_ui_section_ids,
    format_official_conviction_line,
    expand_article_ids,
    split_pipe_conviction_text,
    LEGACY_COMBINED_ARTICLE_EXPAND,
    _TRAFFIC_ARTICLE_ID_ALIASES,
    _TRAFFIC_SYSTEM_ARTICLE_KEYS,
    _TRAFFIC_REGULATION_PARAGRAPH_KEYS,
    _STATUTE_KEY_ALIASES,
)


def _normalize_statute_key(raw_code: str) -> str:
    text = str(raw_code or "").strip()
    text = re.sub(r"^(?:المادة|الفقرة|اللائحة)\s*", "", text).strip()
    text = text.strip("() ").strip()
    text = re.sub(r"\s*/\s*الفقرة\s*", "/", text)
    text = re.sub(r"\s*-\s*.+$", "", text).strip()
    text = re.sub(r"\s+", " ", text)
    text = text.replace("،", ",").strip()
    if text in _STATUTE_KEY_ALIASES:
        return _STATUTE_KEY_ALIASES[text]
    return text

def _lookup_statutory_text(raw_code: str) -> str:
    if not raw_code:
        return ""
    cleaned_cite = _official_article_cite(
        f"المادة ({raw_code})" if not re.search(r"المادة|الفقرة|اللائحة", str(raw_code)) else str(raw_code)
    )
    candidates = [
        _normalize_statute_key(raw_code),
        _normalize_statute_key(cleaned_cite),
        str(raw_code or "").strip(),
    ]
    for key in candidates:
        if key and key in TRAFFIC_STATUTORY_TEXTS:
            return TRAFFIC_STATUTORY_TEXTS[key]
    return ""

def _display_article_code(raw_code: str) -> str:
    cleaned = _official_article_cite(
        f"المادة ({raw_code})"
        if not re.search(r"المادة|الفقرة|اللائحة", str(raw_code))
        else str(raw_code)
    )
    return _normalize_statute_key(cleaned) or str(raw_code or "").strip()

def _is_regulation_paragraph_key(code_key: str) -> bool:
    key = _normalize_statute_key(code_key)
    if key in _TRAFFIC_REGULATION_PARAGRAPH_KEYS:
        return True
    if key in _TRAFFIC_SYSTEM_ARTICLE_KEYS:
        return False
    if re.match(r"^(?:8|28|32|50|54|55|56|60|62|63)/\d", key):
        return True
    return False

def _parent_system_article_key(code_key: str) -> str:
    key = _normalize_statute_key(code_key)
    for prefix, parent in (
        ("50/", "50"),
        ("32/", "32"),
        ("60/", "60"),
        ("55/", "55"),
        ("56/", "56"),
        ("62/", "62"),
        ("63/", "63"),
        ("28/", "28"),
        ("8/", "8/ج"),
    ):
        if key.startswith(prefix):
            return parent
    if "/" in key:
        return key.split("/", 1)[0]
    return key

def _format_statutory_bullet(code_key: str, text: str) -> str:
    key = _normalize_statute_key(code_key)
    body = str(text or "").strip()
    if _is_regulation_paragraph_key(key):
        parent = _parent_system_article_key(key)
        return f"▪ المادة ({parent}) من نظام المرور والفقرة ({key}) من لائحته التنفيذية: «{body}»"
    return f"▪ نص المادة ({key}) من نظام المرور: «{body}»"

def _scrub_regulation_phrasing(text: str) -> str:
    """أزل التكرار الخاطئ: من اللائحة التنفيذية من نظام المرور ولائحته التنفيذية."""
    body = str(text or "")
    replacements = (
        ("من اللائحة التنفيذية من نظام المرور ولائحته التنفيذية", "من اللائحة التنفيذية لنظام المرور"),
        ("من اللائحة التنفيذية من نظام المرور", "من اللائحة التنفيذية لنظام المرور"),
        ("من نظام المرور ولائحته التنفيذية من اللائحة التنفيذية", "من اللائحة التنفيذية لنظام المرور"),
    )
    for a, b in replacements:
        body = body.replace(a, b)
    return body

def _format_article_cite_for_report(code: str) -> str:
    """صيغة إسناد مختصرة في النتائج/الرأي دون تسمية فرع اللائحة «مادة»."""
    key = _display_article_code(code)
    if _is_regulation_paragraph_key(key):
        parent = _parent_system_article_key(key)
        return f"المادة ({parent}) والفقرة ({key}) من اللائحة التنفيذية لنظام المرور"
    return f"المادة ({key}) من نظام المرور"

def _statutory_lines_for_reason(reason_line: str, printed_articles=None) -> list:
    """يُرجع نصوص المواد مع طباعة كل مادة مرة واحدة فقط عبر printed_articles."""
    printed = printed_articles if isinstance(printed_articles, set) else set()
    line = str(reason_line or "")
    codes = []
    seen = set()
    # يلتقط المادة (...) أو الفقرة (...) أو اللائحة (...)
    for match in re.finditer(r"(?:المادة|الفقرة|اللائحة)\s*\(([^)]+)\)", line):
        raw = (match.group(1) or "").strip()
        # تجاهل قوائم الفقرات المركّبة داخل القوس مثل 60/1، 60/2، 60/3 — تُلتقط لاحقاً مفردة إن وُجدت
        if "،" in raw or "," in raw:
            for part in re.split(r"[،,]", raw):
                part = part.strip()
                if not part:
                    continue
                display = _display_article_code(part)
                if not display or display in seen or display in printed:
                    continue
                text = _lookup_statutory_text(part)
                if not text:
                    continue
                seen.add(display)
                printed.add(display)
                codes.append(_format_statutory_bullet(display, text))
            continue
        display = _display_article_code(raw)
        if not display or display in seen or display in printed:
            continue
        text = _lookup_statutory_text(raw)
        if not text:
            continue
        seen.add(display)
        printed.add(display)
        codes.append(_format_statutory_bullet(display, text))
    return codes

def _join_technical_drafts(drafts) -> str:
    sep = " كما تبين من المعاينة الفنية أنه "
    parts = []
    for draft in drafts or []:
        text = str(draft or "").strip()
        if not text:
            continue
        # اضغط تكرار البادئة داخل المسودة الواحدة إلى مرة واحدة
        text = re.sub(
            r"^(?:كما تبين من المعاينة الفنية(?:\s+أنه)?\s*)+",
            "كما تبين من المعاينة الفنية ",
            text,
        ).strip()
        if not parts:
            parts.append(text)
            continue
        if _TECHNICAL_DRAFT_PREFIX_RE.match(text):
            parts.append(" " + text)
        else:
            parts.append(sep + text)
    joined = "".join(parts)
    # أزل التكرار المتلاصق: «...أنه كما تبين من المعاينة الفنية...» أو تكرار البادئة
    joined = re.sub(
        r"كما تبين من المعاينة الفنية(?:\s+أنه)?\s+كما تبين من المعاينة الفنية(?:\s+أنه)?",
        "كما تبين من المعاينة الفنية",
        joined,
    )
    joined = re.sub(
        r"(?:كما تبين من المعاينة الفنية(?:\s+أنه)?\s*){2,}",
        "كما تبين من المعاينة الفنية ",
        joined,
    )
    return joined.strip()

def _at_fault_party_phrase() -> str:
    """عبارة الطرف المتسبب لربط صياغة كيفية الوقوع بصيغة جازمة — _v3_at_fault_drivers_ok."""
    try:
        selected = str(get_form_value("liability_ratio_select") or st.session_state.get(SAVED_LIABILITY_RATIO_SELECT) or "")
        try:
            selected = _coerce_liability_ratio_for_current_case(selected)
        except Exception:
            pass
        lookup = globals().get("_LIABILITY_RATIO_LOOKUP") or {}
        p1, p2 = lookup.get(selected, (100, 0))
        idx = 1 if int(p1 or 0) >= int(p2 or 0) else 2
        parties = list(st.session_state.get("parties") or [])
        drivers = [p for p in parties if isinstance(p, dict) and not _is_non_driver_role(p.get("المشاركة"))]
        if 0 <= idx - 1 < len(drivers):
            row = drivers[idx - 1]
        else:
            row = parties[idx - 1] if 0 <= idx - 1 < len(parties) and isinstance(parties[idx - 1], dict) else {}
        return _party_result_role_name(idx, row or {"الطرف": f"الطرف {idx}"})
    except Exception:
        return "قائد مركبة الطرف الأول"

def _personalize_technical_draft(text: str, actor: str) -> str:
    """اربط مسودة الكيفية بالطرف المتسبب وأزل صيغ الشك بـ«أو» عند وصف السيطرة/السرعة."""
    body = str(text or "").strip()
    if not body:
        return ""
    actor = str(actor or "قائد مركبة الطرف الأول").strip()
    for generic in (
        "قائد المركبة المتسببة",
        "قائد المركبة",
        "السائق",
    ):
        if generic in body and actor not in body:
            body = body.replace(generic, actor, 1)
            break
    if any(k in body for k in ("عدم سيطرة", "السيطرة", "مواءمة", "يكيف", "تكييف", "تكييف السرعة")):
        body = (
            f"نتيجة عدم سيطرة {actor} على مركبته وعدم مواءمة سرعته مع ظروف ومنعطفات الطريق "
            "بما يحقق السلامة العامة لمستخدمي الطريق."
        )
    body = re.sub(r"\s+أو\s+لم\s+", " و", body)
    return body

# عبارات فعلية جازمة لبنود المحرك (بلا تخيير بـ«أو»)
_ARTICLE_NARRATIVE_ACTIONS = {
    "art_8_c": "عدم وجود تأمين سارٍ يغطي المسؤولية المدنية للمركبة وقت الحادث",
    "art_28": "نقله أحمالاً مخالفة للأوزان والأبعاد مع عدم تغطية الحمولة المنقولة وتثبيتها وفق قواعد السلامة",
    "art_32": "قيادته المركبة قبل الحصول على رخصة القيادة اللازمة نظاماً",
    "art_77": "سماح مالك المركبة والمسؤول عنها لشخص غير حاصل على رخصة القيادة بقيادتها",
    "art_32_3": "قيادته المركبة برخصة لا تتناسب مع حجمها ونوع استخدامها",
    "art_33_expired": "قيادته برخصة قيادة منتهية الصلاحية",
    "art_33_carry": "عدم حمله رخصة القيادة ورخصة السير أثناء القيادة",
    "art_14_reg_expired": "قيادته المركبة برخصة سير منتهية الصلاحية",
    "art_50_control_speed": "عدم سيطرته على مركبته وعدم مواءمة سرعته مع ظروف ومنعطفات الطريق بما يحقق السلامة العامة لمستخدمي الطريق",
    "art_50_2_4_vehicle_control": "عدم سيطرته على مركبته وفق السرعة النظامية وظروف الطريق بما يحقق السلامة العامة لمستخدمي الطريق",
    "art_50_9_3_adapt_speed": "عدم تخفيفه السرعة في المنعطفات والمنحدرات والازدحام وعند ضعف الرؤية",
    "art_50_sudden_brake": "استعماله المكابح فجأة دون ضرورة سلامة",
    "art_50_lanes": "عدم التزامه بحدود المسارات المحددة على الطريق وتخطيه الخطوط الطولية المتصلة",
    "art_50_right_side": "عدم التزامه الجانب الأيمن من الطريق وعدم ترك مسافة جانبية كافية عند التلاقي",
    "art_53_right_side_rule": "عدم التزامه جهة السير اليمنى المقررة نظاماً",
    "art_50_2_12_multi_lane": "عدم التزامه بمسارات نهر الطريق وفق الفقرة (50/2/12)",
    "art_50_2_20_meeting_clearance": "عند التلاقي لم يقترب من حافة المسار ولم يترك مسافة جانبية كافية",
    "art_50_2_23_keep_right_cases": "عدم التزامه أقصى الجانب الأيمن في الحالات التي توجب ذلك نظاماً",
    "art_50_lane_change": "انحرافه عن مساره وتغيير اتجاهه دون التأكد من خلو الاتجاه ودون إعطاء الإشارة ومنح الأفضلية",
    "art_50_u_turn": "دورانه للخلف دون مراعاة أفضلية المركبات القادمة",
    "art_50_following": "سيره خلف المركبة الأمامية دون ترك مسافة كافية تتناسب مع السرعة",
    "art_50_overtake": "تجاوزه في موضع يُمنع فيه التجاوز",
    "art_50_priority": "دخوله التقاطع والطريق الرئيسي دون منح أولوية المرور لمن له الأفضلية نظاماً",
    "art_50_2_14_intersection_caution": "اقترابه من التقاطع دون تهدئة كافية ودون تمكين نفسه من إيقاف المركبة لمن لهم الأولوية",
    "art_50_6_1_1_priority_rules": "عدم مراعاته قواعد الأفضلية في التقاطع أو الدوار أو التقاء الطريق الرئيسي بالفرعي",
    "art_50_left_turn_oncoming": "التفافه إلى اليسار دون الالتزام بالمسار النظامي ودون إعطاء الإشارة والتأكد من خلو الاتجاه",
    "art_50_2_24_deviation_signal": "شروعه في الانحراف أو الالتفاف دون التأكد من إمكان إجرائه بأمان ودون إعطاء الإشارة الكافية",
    "art_50_7_6_left_turn_lane": "التفافه إلى اليسار من غير الالتزام بالمسار النظامي للالتفاف يساراً",
    "art_50_right_turn_wide_swing": "التفافه إلى اليمين دون التزام الطرف الأيمن أو الأسهم المحددة",
    "art_50_7_3_right_turn_edge": "التفافه إلى اليمين دون التزام الطرف الأيمن للطريق",
    "art_50_uphill": "عدم منحه الأفضلية للمركبة الصاعدة عند التلاقي في طريق يتعذر فيه السير المتزامن",
    "art_50_red_light": "تجاوزه الإشارة الحمراء وخط الوقوف أثناء النور الملزم بالتوقف",
    "art_53_wrong_way": "قيادته المركبة باتجاه معاكس لحركة السير المقررة",
    "art_62_distraction": "انشغاله عن مراقبة الطريق أثناء القيادة",
    "art_50_reverse": "رجوعه إلى الخلف في الطريق العام دون التأكد من خلو المسار",
    "art_50_parking": "إيقافه المركبة بصورة خاطئة بما عرّض مستخدمي الطريق للخطر",
    "art_55_driver": "تعريضه المشاة للخطر وعدم منحهم أفضلية المرور",
    "art_55_pedestrian": "عبور عابر الطريق من غير الأماكن المخصصة دون التأكد من خلو الطريق",
    "art_60_animals": "ترك حيوان سائب في حرم الطريق",
    "art_60_5_animal_liability": "ثبوت مسؤولية مالك الحيوان أو المسؤول عنه في الحادث",
    "art_50_1_9_animals_away": "ترك الحيوانات قرب حرم الطريق بدون حراسة أو تقييد محكم",
    "art_62_2_3_animals_road": "تفريطه بعدم إبعاد الحيوانات عن حرم الطريق أو السماح بعبورها من غير الأماكن المخصصة",
    "art_63_flee": "مغادرته موقع الحادث دون إبلاغ الإدارة المختصة ودون تقديم المساعدة الممكنة",
    "art_63_hit_and_run": "عدم توقفه في مكان الحادث وعدم إبلاغ الإدارة المختصة",
    "art_63_1_stop_and_report": "عدم إيقافه المركبة في مكان الحادث أو عدم إبلاغ الإدارة المختصة أو عدم تقديم المساعدة للمصابين",
    "art_63_2_leave_or_swap": "مغادرته موقع الحادث أو استبدال السائق أو طمس المعالم أو الفرار دون إبلاغ الإدارة المختصة",
    "art_62_serious": "تسببه في حادث مروري مقترن بالتعدي والتفريط نتج عنه وفاة وإصابة جسيمة",
    "art_62_1_death_or_loss": "ارتكابه حادثاً مرورياً متعدياً أو مفرطاً نتج عنه وفاة أو زوال عضو أو تعطيل منفعته",
    "art_62_2_injury_over_15": "ارتكابه حادثاً مرورياً متعدياً أو مفرطاً نتج عنه إصابة تزيد مدة شفائها على خمسة عشر يوماً",
    "art_62_2_grave": "ارتكابه حادثاً مرورياً متعدياً ومفرطاً نتج عنه وفاة وإصابة جسيمة",
    "art_50_60_1_pedestrian_caution": "عدم أخذه الحيطة والحذر اللازمين أثناء السير",
    "art_50_54_pedestrian_priority": "عدم إعطائه أفضلية المرور للمشاة أثناء عبورهم في المسارات المخصصة لهم",
    "art_56_1_2_pedestrian_crossing": "عبور المشاة للطريق من غير الأماكن المخصصة لهم دون التأكد من خلو الطريق",
    "art_56_table1_5_pedestrian_signals": "عدم تقيد المشاة بالإشارات الخاصة بهم وسيرهم داخل نهر الطريق",
}

def _strip_doubt_or(text: str) -> str:
    """أزل صيغ التخيير المبهمة بـ«أو» من السرد المروري."""
    body = str(text or "")
    body = re.sub(r"\s+أو\s+لم\s+", " و", body)
    body = re.sub(r"\s+أو\s+لا\s+", " و", body)
    body = body.replace(" فقد قائد المركبة السيطرة أو لم يكيف سرعته", " فقد قائد المركبة السيطرة ولم يواءم سرعته")
    body = body.replace("السيطرة أو لم يكيف", "السيطرة ولم يواءم")
    return body

def _narrative_ordinal_ar(idx: int) -> str:
    return {1: "الأولى", 2: "الثانية", 3: "الثالثة", 4: "الرابعة"}.get(int(idx) or 1, str(idx))

def _driver_party_for_slot(slot_index: int, parties=None) -> dict:
    parties = list(parties if parties is not None else (st.session_state.get("parties") or []))
    drivers = [p for p in parties if isinstance(p, dict) and not _is_non_driver_role(p.get("المشاركة"))]
    if 0 <= int(slot_index) - 1 < len(drivers):
        return drivers[int(slot_index) - 1]
    if 0 <= int(slot_index) - 1 < len(parties) and isinstance(parties[int(slot_index) - 1], dict):
        return parties[int(slot_index) - 1]
    return {}

def _vehicle_for_party_index(party_index: int, parties=None, vehicles=None) -> dict:
    # _v3_narrative_driver_slot_ok
    parties = list(parties if parties is not None else (st.session_state.get("parties") or []))
    vehicles = list(vehicles if vehicles is not None else (st.session_state.get("vehicles") or []))
    party = _driver_party_for_slot(party_index, parties)
    plabel = _canonical_party_label(party.get("الطرف")) or str(party.get("الطرف") or f"الطرف {party_index}").strip()
    for veh in vehicles:
        if not isinstance(veh, dict):
            continue
        if (_canonical_party_label(veh.get("الطرف")) or str(veh.get("الطرف") or "").strip()) == plabel:
            return veh
    if 0 <= party_index - 1 < len(vehicles) and isinstance(vehicles[party_index - 1], dict):
        return vehicles[party_index - 1]
    return {}

def _companion_count_for_party(party_index: int, parties=None) -> int:
    parties = list(parties if parties is not None else (st.session_state.get("parties") or []))
    if not parties or party_index < 1:
        return 0
    total = 0
    for party in parties:
        if not isinstance(party, dict) or not _is_companion_role(party.get("المشاركة")):
            continue
        if _lookup_companion_vehicle_ordinal(party, parties) == int(party_index):
            total += 1
    return total

def _describe_party_vehicle_intro(party_index: int, *, counterpart: bool = False) -> str:
    """وصف ميداني للمركبة/السائق دون لوحات أو سنوات صنع — الترقيم حسب ترتيب السائقين."""
    parties = list(st.session_state.get("parties") or [])
    drivers = [p for p in parties if isinstance(p, dict) and not _is_non_driver_role(p.get("المشاركة"))]
    # party_index هنا = رقم المركبة/السائق (1،2،…) وليس فهرس صف في parties
    party = _driver_party_for_slot(party_index, parties)
    if not party and 0 <= party_index - 1 < len(parties) and isinstance(parties[party_index - 1], dict):
        party = parties[party_index - 1]
    role = str((party or {}).get("المشاركة") or "")
    name = str((party or {}).get("الاسم") or "").strip()
    if _is_pedestrian_party(party) or "مشاة" in role or "عابر" in role:
        who = f"عابر الطريق (المشاة) / {name}" if name else "عابر الطريق (المشاة)"
        return (("وفي المقابل يتواجد " if counterpart else "يتواجد ") + who)
    veh = _vehicle_for_party_index(party_index, parties)
    vtype = str(veh.get("نوع المركبة") or "").strip() or "مركبة"
    ord_ar = _narrative_ordinal_ar(party_index)
    lead = "وفي المقابل / المسار الآخر تسير" if counterpart else "أثناء سير"
    driver = f"بقيادة / {name}" if name else "بقيادة قائدها"
    clause = f"{lead} المركبة {ord_ar} ({vtype}) {driver}"
    comps = []
    for companion in parties:
        if not isinstance(companion, dict) or companion is party:
            continue
        if not _is_companion_role(companion.get("المشاركة")):
            continue
        if _lookup_companion_vehicle_ordinal(companion, parties) != int(party_index):
            continue
        companion_name = str(companion.get("الاسم") or "").strip()
        comps.append(companion_name or "مرافق")
    if comps:
        clause += f"، وبصحبته ({len(comps)}) من المرافقين في المركبة {ord_ar}"
    return clause

def _article_action_phrase(article: dict) -> str:
    aid = str((article or {}).get("id") or "")
    if aid == "art_50_60_1_pedestrian_caution" and not _accident_involves_pedestrians():
        return "عدم أخذه الحيطة والحذر اللازمين أثناء السير"
    if aid in {"art_55_driver", "art_50_54_pedestrian_priority", "art_55_pedestrian",
               "art_56_1_2_pedestrian_crossing", "art_56_table1_5_pedestrian_signals"} and not _accident_involves_pedestrians():
        return ""
    if aid in _ARTICLE_NARRATIVE_ACTIONS:
        phrase = _ARTICLE_NARRATIVE_ACTIONS[aid]
        if not _accident_involves_pedestrians():
            phrase = phrase.replace("لتفادي تعريض المشاة للخطر", "").replace("تعريض المشاة للخطر", "تعريض مستخدمي الطريق للخطر")
            phrase = re.sub(r"\s{2,}", " ", phrase).strip(" ،")
        return phrase
    # من resultPoint: حوّل إلى مصدر مضاف بعد تنظيف «أو»
    rp = str((article or {}).get("resultPoint") or (article or {}).get("label") or "").strip()
    if " - " in rp:
        rp = rp.split(" - ", 1)[-1].strip()
    rp = rp.rstrip(".")
    rp = rp.replace(" أو ", " و")
    if not rp:
        return ""
    # إن بدأت بفعل ماضٍ أبقها، وإلا صُغها كمصدر
    if rp.startswith(("عدم ", "قياد", "استعمال", "تجاوز", "دخول", "انحراف", "سير", "مغادر", "ترك", "عبور", "سماح", "نقل", "انشغال")):
        return rp
    return f"مخالفته المتمثلة في {rp}"

def _collision_phrase() -> str:
    acc_type = str(
        st.session_state.get("p1_acc_type_choice")
        or st.session_state.get("p1_acc_type")
        or ""
    ).strip()
    scenario = str(st.session_state.get("sketch_scenario") or "").strip()
    matched = _match_scenario(scenario) if scenario else ""
    if matched:
        return matched
    mapping = {
        "تصادم مركبتين": "تصادم بين المركبتين",
        "دهس مشاة": "دهس لعابر الطريق (المشاة)",
        "انقلاب": "انقلاب المركبة",
        "تصادم متعدد": "تصادم متعدد بين المركبات",
        "اصطدام بجسم ثابت": "اصطدام بجسم ثابت",
    }
    return mapping.get(acc_type, acc_type or "التصادم")

def _results_summary_phrase() -> str:
    try:
        raw = _strip_results_lead_in(build_accident_results_text())
    except Exception:
        raw = _read_tab3_saved_text("accident_results") if "accident_results" in TAB3_LOCKED_TEXT_BY_ID else ""
    lines = [ln.strip(" .-") for ln in str(raw or "").splitlines() if ln.strip()]
    # أزل الترقيم 1- 
    cleaned = []
    for ln in lines:
        ln = re.sub(r"^\d+\s*-\s*", "", ln).strip().rstrip(".")
        if ln:
            cleaned.append(ln)
    if cleaned:
        return "، ".join(cleaned[:6])
    bits = []
    try:
        deaths = int(st.session_state.get("p1_acc_deaths") or 0)
        injuries = int(st.session_state.get("p1_acc_injuries") or 0)
    except Exception:
        deaths, injuries = 0, 0
    if deaths:
        bits.append("وفيات" if deaths > 1 else "وفاة")
    if injuries:
        bits.append("إصابات" if injuries > 1 else "إصابة")
    bits.append("تلفيات بالمركبات")
    if st.session_state.get(SAVED_HAS_PROP) or st.session_state.get("results_property_damage_enabled"):
        bits.append("تلفيات ممتلكات")
    if st.session_state.get(SAVED_HAS_ANIMALS) or st.session_state.get("results_animal_loss_enabled"):
        bits.append("نفوق حيوانات")
    return " و".join(bits) if bits else "تلفيات مادية"

def _causes_clause_for_party(party_index: int, articles: list) -> str:
    actions = []
    for art in articles or []:
        phrase = _article_action_phrase(art)
        if phrase and phrase not in actions:
            actions.append(phrase)
    if not actions:
        return ""
    ord_ar = _narrative_ordinal_ar(party_index)
    if len(actions) == 1:
        joined = actions[0]
    elif len(actions) == 2:
        joined = f"{actions[0]}، و{actions[1]}"
    else:
        joined = "، و".join(actions[:-1]) + f"، و{actions[-1]}"
    # صياغات خاصة للسيطرة
    if any("عدم سيطرته" in a or "مواءمة سرعته" in a for a in actions):
        tail = " مما أدى إلى فقدانه السيطرة على مركبته وانحرافها عن مسارها الآمن"
    else:
        tail = " مما أدى إلى وقوع الحادث"
    return f"وبسبب {joined}{tail}"

def _narrative_quick_options_from_session() -> dict:
    """خيارات سريعة فوق كيفية الوقوع + أي بيانات متاحة من الكروكي."""
    direction = str(
        st.session_state.get("narrative_travel_direction")
        or st.session_state.get("sketch_travel_direction")
        or st.session_state.get("p1_travel_direction")
        or ""
    ).strip()
    maneuver = str(
        st.session_state.get("narrative_maneuver_type")
        or st.session_state.get("sketch_maneuver_type")
        or st.session_state.get("p1_acc_cause")
        or ""
    ).strip()
    impact = str(
        st.session_state.get("narrative_impact_point")
        or st.session_state.get("sketch_impact_point")
        or ""
    ).strip()
    lane1 = str(st.session_state.get("narrative_lane_p1") or st.session_state.get("sketch_lane_p1") or "").strip()
    lane2 = str(st.session_state.get("narrative_lane_p2") or st.session_state.get("sketch_lane_p2") or "").strip()
    return {
        "direction": direction,
        "maneuver": maneuver,
        "impact": impact,
        "lane1": lane1,
        "lane2": lane2,
    }


def generate_full_accident_narrative(selected_article_ids=None, **_kwargs) -> str:
    """سرد مروري فني يركّز على آلية الوقوع ميدانياً دون بيانات مكررة من جداول التقرير."""
    selected_ids = list(selected_article_ids if selected_article_ids is not None else (st.session_state.get("selected_articles") or []))
    aliases = globals().get("_TRAFFIC_ARTICLE_ID_ALIASES") or {}
    norm_ids = []
    for aid in selected_ids:
        aid = aliases.get(aid, aid)
        if aid in TRAFFIC_LAW_BY_ID and aid not in norm_ids:
            norm_ids.append(aid)
    try:
        norm_ids = list(expand_article_ids(norm_ids))
    except Exception:
        pass
    selected_articles = [TRAFFIC_LAW_BY_ID[aid] for aid in norm_ids if aid in TRAFFIC_LAW_BY_ID]

    parties = [p for p in (st.session_state.get("parties") or []) if isinstance(p, dict)]
    drivers = [p for p in parties if not _is_non_driver_role(p.get("المشاركة"))]
    quick = _narrative_quick_options_from_session()

    location = str(
        st.session_state.get("sketch_road_name")
        or _read_core_accident_value("p1_acc_location")
        or st.session_state.get("p1_acc_location")
        or ""
    ).strip()

    paragraphs = []

    # أ) الطريق واتجاه السير ومسار كل مركبة قبل الحادث
    place = f"على طريق / موقع ({location})" if location else "في موقع الحادث"
    dir_bit = f"، باتجاه السير ({quick['direction']})" if quick.get("direction") else ""
    p1_intro = _describe_party_vehicle_intro(1, counterpart=False)
    if quick.get("lane1"):
        p1_intro += f" في المسار ({quick['lane1']})"
    line1 = f"{place}{dir_bit}، {p1_intro}" if p1_intro else f"{place}{dir_bit}"

    acc_type = str(st.session_state.get("p1_acc_type_choice") or st.session_state.get("p1_acc_type") or "").strip()
    line1_extra = ""
    if acc_type == "دهس مشاة" or any(_is_pedestrian_party(p) for p in parties):
        ped_idx = None
        for i, p in enumerate(parties, start=1):
            if _is_pedestrian_party(p):
                ped_idx = i
                break
        if ped_idx:
            # للمشاة استخدم وصف مباشر دون خلط بترقيم السائقين
            pname = str(parties[ped_idx - 1].get("الاسم") or "").strip()
            who = f"عابر الطريق (المشاة) / {pname}" if pname else "عابر الطريق (المشاة)"
            line1_extra = f"، وفي المقابل يتواجد {who}"
        else:
            line1_extra = "، وفي المقابل يتواجد عابر الطريق (المشاة)"
    elif acc_type == "اصطدام بجسم ثابت":
        line1_extra = "، وفي المقابل يوجد جسم ثابت في حرم الطريق"
    elif any(x in acc_type for x in ("حيوان",)) or st.session_state.get(SAVED_HAS_ANIMALS):
        line1_extra = "، وفي المقابل يتواجد حيوان سائب في حرم الطريق"
    elif len(drivers) >= 2 or acc_type in ("تصادم مركبتين", "تصادم متعدد"):
        p2_intro = _describe_party_vehicle_intro(2, counterpart=True)
        if quick.get("lane2"):
            p2_intro += f" في المسار ({quick['lane2']})"
        line1_extra = "، " + p2_intro

    # ب) الحركة/المناورة المسببة ونوع وموضع الالتقاء
    cause_parts = []
    maneuver = quick.get("maneuver") or ""
    actions = [_article_action_phrase(a) for a in selected_articles]
    actions = [a for a in actions if a]
    # أزل تكرار عبارات الأفعال بعد التطبيع
    _seen_actions: set[str] = set()
    _uniq_actions = []
    for _act in actions:
        _ak = re.sub(r"\s+", " ", str(_act or "").strip())
        if _ak and _ak not in _seen_actions:
            _seen_actions.add(_ak)
            _uniq_actions.append(_act)
    actions = _uniq_actions
    control_actions = [a for a in actions if "عدم سيطر" in a]
    other_actions = [a for a in actions if a not in control_actions]

    # الفاصلة بعد اسم/وصف الطرف الأول قبل «وعدم سيطرة...» بدل النقطة
    if control_actions:
        ctrl_joined = (
            control_actions[0]
            if len(control_actions) == 1
            else "، و".join(control_actions[:-1]) + f"، و{control_actions[-1]}"
        )
        base = (line1 + line1_extra).rstrip(" .،")
        paragraphs.append(_strip_doubt_or(f"{base}، و{ctrl_joined}."))
        actions = other_actions
    else:
        paragraphs.append(_strip_doubt_or(line1 + line1_extra + "."))

    if maneuver and actions:
        joined = "، و".join(actions) if len(actions) > 1 else actions[0]
        cause_parts.append(
            f"وبسبب المناورة ({maneuver}) وما صاحبها من {joined}"
        )
    elif maneuver and not control_actions:
        cause_parts.append(f"وبسبب المناورة ({maneuver})")
    elif actions:
        if len(actions) == 1:
            joined = actions[0]
        else:
            joined = "، و".join(actions[:-1]) + f"، و{actions[-1]}"
        cause_parts.append(
            f"وبسبب عدم التزام قائد المركبة {_narrative_ordinal_ar(1)} بواجبات القيادة الآمنة، و{joined}"
        )
    elif str(st.session_state.get("p1_acc_cause") or "").strip() and not control_actions:
        cause_parts.append(f"وبسبب {str(st.session_state.get('p1_acc_cause')).strip()}")
    if cause_parts:
        paragraphs.append(_strip_doubt_or(cause_parts[0].rstrip(".") + "."))

    collision = _collision_phrase()
    impact = quick.get("impact") or ""
    head_on_hint = "وجهاً" in (maneuver or "") or "أمامي" in (maneuver or "") or "وجهاً" in (collision or "")
    if acc_type == "دهس مشاة":
        collide_line = "وقد نتج عن ذلك دهس عابر الطريق (المشاة)"
    elif impact:
        collide_line = f"وقد نتج عن ذلك {impact}"
    elif "خلفي" in collision:
        collide_line = "وقد نتج عن ذلك اصطدام من الخلف بالمركبة الأمامية"
    elif "جانبي" in collision or "يوتيرن" in collision:
        collide_line = "وقد نتج عن ذلك اصطدام جانبي بين المركبتين"
    elif head_on_hint or "أمامي" in collision:
        # نقطة في نهاية جملة نوع التصادم: «وجهاً لوجه.»
        collide_line = "وقد نتج عن ذلك اصطدام وجهاً لوجه."
    elif "انقلاب" in collision:
        collide_line = "وقد نتج عن ذلك انقلاب المركبة عن مسارها"
    elif "جسم" in collision:
        collide_line = "وقد نتج عن ذلك اصطدام بجسم ثابت في موقع الحادث"
    elif "حيوان" in collision:
        collide_line = "وقد نتج عن ذلك اصطدام بحيوان سائب في حرم الطريق"
    else:
        collide_line = f"وقد نتج عن ذلك {collision}" if collision else "وقد نتج عن ذلك التصادم بين أطراف الحادث"
    paragraphs.append(_strip_doubt_or(collide_line.rstrip(".") + "."))

    # ج) حركة ما بعد التصادم وموضع الاستقرار النهائي كما في الكروكي
    settle = (
        "وبعد التصادم استمرت حركة المركبات وفق زخم الارتطام ثم استقرت في مواضعها النهائية "
        "الموضحة في الرسم الكروكي المرفق."
    )
    paragraphs.append(_strip_doubt_or(settle))

    narrative = "\n".join(p.strip() for p in paragraphs if p and p.strip())
    narrative = _scrub_regulation_phrasing(_strip_doubt_or(narrative)).strip()
    # احذف أي بقايا نسب مئوية أو طقس أو لوحات إن تسربت
    narrative = re.sub(r"\(?\s*\d{1,3}\s*%\s*\)?", "", narrative)
    narrative = re.sub(r"وحالة الطقس\s*\([^)]*\)", "", narrative)
    narrative = re.sub(r"لوحة\s+[^\s،.]+", "", narrative)
    narrative = re.sub(r"سنة\s*الصنع\s*[^\s،.]*", "", narrative)
    # اضبط الترقيم: فاصلة قبل «وعدم سيطرة» لا نقطة
    narrative = re.sub(r"([^\s])\.\s*وعدم\s+سيطر", r"\1، وعدم سيطر", narrative)
    narrative = re.sub(r"\s{2,}", " ", narrative)
    narrative = re.sub(r"\s+([،.])", r"\1", narrative)
    if not _accident_involves_pedestrians():
        narrative = re.sub(r"و?تعريض\s+المشاة\s+للخطر", "", narrative)
    return narrative.strip()


def apply_full_accident_narrative(*, force: bool = False, selected_article_ids=None) -> str:
    """اكتب السرد الكامل في حقل كيفية وقوع الحادث (مع تجاوز القفل اليدوي عند force)."""
    text = generate_full_accident_narrative(selected_article_ids)
    if not text:
        return ""
    if force:
        try:
            st.session_state["technical_description_is_manual"] = False
        except Exception:
            pass
        _write_tab3_saved_text("technical_description", text, mark_manual=False)
        _bump_tab3_text_rev("technical_description")
    else:
        _set_tab3_generated_text("technical_description", text)
    return text

def generate_accident_report_fields(selected_article_ids):
    """توليد كيفية الوقوع الكاملة والنصوص الحرفية للإدانة — نتائج الحادث من الأطراف/المركبات."""
    selected_ids = list(selected_article_ids or [])
    selected_articles = [article for article in TRAFFIC_LAW_ARTICLES if article["id"] in set(selected_ids)]
    if not selected_articles:
        full = generate_full_accident_narrative([])
        return {
            "resultsText": "",
            "technicalDraftText": full,
            "legalOpinionText": "",
            "hasCriminalSuspicion": False,
        }
    has_criminal_suspicion = any(article["isQuasiCriminal"] for article in selected_articles)
    technical_draft_text = generate_full_accident_narrative(list(selected_ids))
    # نص حرفي للمواد المختارة فقط — بلا عبارات إنشائية عامة أو مواد افتراضية
    legal_opinion_text = "\n".join(_literal_conviction_texts(selected_ids))
    return {
        "resultsText": "",
        "technicalDraftText": technical_draft_text,
        "legalOpinionText": legal_opinion_text,
        "hasCriminalSuspicion": has_criminal_suspicion,
    }

ACTIONS_SCENARIOS = {
    "1. صلح وتنازل ميداني نهائي": (
        "تم إفهام الأطراف بحقوقهم النظامية، وانتهى الحادث بالصلح والتنازل الخطي التام بين الطرفين في الموقع دون أي مطالبات مالية أو حقوقية، وأُخلي سبيل الأطراف والمركبات."
    ),
    "2. إحالة للتقدير وشركة التأمين (تأمين ساري)": (
        "تم استكمال إجراءات المعاينة والرسم الكروكي، وإشعار الأطراف بمراجعة مركز تقدير أضرار المركبات (تقدير) ومطالبة شركة التأمين إلكترونياً بالحق الخاص."
    ),
    "3. عدم وجود تأمين / تعذر الصلح (إحالة للمحكمة المرورية)": (
        "لعدم وجود تأمين ساري وتعذر الصلح، تم توجيه المتضرر لمركز التقدير لتثبيت قيمة التلفيات، واستكمال أوراق المعاملة لإحالتها إلى المحكمة المختصة (الدائرة المرورية) للفصل في الحق الخاص."
    ),
    "4. حادث إصابات (إسعاف وطلب تقارير طبية)": (
        "تم إسعاف المصابين عبر الهلال الأحمر إلى المستشفى، ومخاطبة المستشفى لتزويدنا بالتقرير الطبي الأولي والنهائي موضحاً به مدة الشفاء، واتخاذ الإجراء النظامي بحق المتسبب (توقيف / كفالة نظامية)."
    ),
    "5. حادث وفاة (إيداع الجثمان وتوقيف وإحالة للنيابة العامة)": (
        "تمت معاينة الموقع ونقل الجثمان إلى ثلاجة الموتى بالمستشفى، وتوقيف السائق المتسبب وحجز المركبات، والرفع بملف القضية كاملاً إلى النيابة العامة بحكم الاختصاص للنظر في الحقين العام والخاص."
    ),
    "6. حادث دهس مشاة": (
        "تم نقل المصاب للمستشفى وطلب التقرير الطبي، ومعاينة نقطة الاصطدام ومسار العبور، وضبط أقوال السائق والشهود ومراجعة الكاميرات المحيطة بالموقع."
    ),
    "7. مخالفة جسيمة موجبة للتوقيف والحق العام (عكس سير / قطع إشارة / تجاوز خاطئ / تفحيط)": (
        "نظراً لارتكاب مخالفة مرورية جسيمة عرضت السلامة العامة للخطر، تم إيقاف السائق المتسبب وحجز المركبة وتطبيق المخالفة النظامية، وإحالة الأوراق لجهة الاختصاص للنظر في الحق العام."
    ),
    "8. اشتباه حالة غير طبيعية أو شبهة جنائية / مضبوطات": (
        "للاشتباه بوضع غير طبيعي أو شبهة جنائية، تم التحفظ الفوري على الأطراف والمركبة وتحرير محضر ضبط بالموجودات، وإحالة السائق للفحص الطبي المخبري وتسليم القضية لجهة الاختصاص (الشرطة / مكافحة المخدرات) مع حفظ الشق المروري."
    ),
    "9. هروب طرف من موقع الحادث (تعميم وبحث وتحري)": (
        "نظراً لهروب أحد أطراف الحادث من الموقع، تم تدوين الأوصاف والمعلومات المتوفرة ومراجعة كاميرات المراقبة، ومخاطبة العمليات للتعميم عن المركبة والبحث والتحري لضبط السائق الهارب."
    ),
    "10. عهدة رسمية أو عسكرية بحوزة أحد الأطراف (سلاح / أجهزة / مناظير)": (
        "تبين أن أحد الأطراف بالزي الرسمي وبحوزته عهدة رسمية (سلاح شخصي / ذخيرة / جهاز اتصال)، وتم جردها والتحفظ عليها بموجب محضر رسمي وتسليمها لمندوب مرجعه الرسمي."
    ),
    "11. طرف مركبة حكومية / رسمية": (
        "نظراً لكون إحدى المركبات حكومية، تم إشعار الجهة الرسمية التابع لها السائق لحضور مندوبها وحصر التلفيات واستكمال الإجراءات المتبعة لمركبات الدولة."
    ),
    "12. تلفيات ممتلكات عامة أو خاصة (عمود إنارة / كهرباء / سياج / لوحة إرشادية)": (
        "تم حصر التلفيات الواقعة على الممتلكات العامة/الخاصة بالمحضر، ومخاطبة الجهة المتضررة (البلدية / شركة الكهرباء / وزارة النقل / المالك) لتقدير قيمة التلفيات ومطالبة المتسبب أو التأمين بها."
    ),
    "13. حادث مفرد لطرف واحد (انقلاب / انحراف / ارتطام بجبل أو عائق ثابت)": (
        "تمت معاينة الموقع وتبين أنه حادث مفرد دون اشتراك طرف آخر أو وجود شبهة جنائية، وتم حصر التلفيات ورفع المركبة لتأمين سلامة الطريق."
    ),
    "14. ارتطام بحيوان سائب (إبل / ماشية)": (
        "تمت معاينة الموقع وتحديد زمن وقوع الحادث وحرم الطريق، والتحري عن مالك الحيوان السائب (عبر الوسم أو الشريحة) لاستدعائه وتطبيق التعليمات واللوائح المنظمة لذلك."
    ),
    "15. قيادة حدث (صغير سن) أو غير مؤهل للقيادة": (
        "تم رصد مخالفة عدم وجود رخصة قيادة، واستدعاء ولي أمر الحدث / مالك المركبة وأخذ الإقرارات والكفالة النظامية (أو الإحالة لدار الملاحظة الاجتماعية في الحوادث الجسيمة)."
    ),
    "16. حجز المركبات بالسطحة وإخلاء الطريق": (
        "تم رفع المركبات المتضررة بواسطة السطحة وإيداعها حجز المرور لعدم صلاحيتها للسير أو لوجود مطالبة قائمة، وإزالة مخلفات الحادث وإعادة فتح الحركة المرورية."
    ),
    "17. تضرر بضائع أو حمولات منقولة (شاحنات)": (
        "تم إثبات حالة الحمولة المتضررة في المحضر وإشعار مالك البضاعة / الناقل لاستكمال إجراءات التقدير والتأمين، وتأمين نقل الحمولة من نهر الطريق."
    ),
    "18. تعذر سحب المركبة أو انتشالها لقاء سقوطها من مرتفع": (
        "تعذر سحب المركبة أو انتشالها من موقع استقرارها وقت المعاينة لقاء سقوطها من مرتفع شديد الوعورة وصعوبة وصول آليات السحب والرفع إليها، وجرى إثبات الحالة في الموقع واتخاذ الإجراءات النظامية اللازمة."
    ),
    "19. عمل محضر مشترك مع الدفاع المدني": (
        "جرى الشخوص لموقع الحادث ومباشرته بالاشتراك مع فرقة الدفاع المدني المختصة، وتم عمل محضر مشترك مع الدفاع المدني يتضمن وقائع الحالة والإجراءات المتخذة في الموقع وإرفاقه بأوراق المعاملة."
    ),
    "20. إيداع جثمان المتوفى بثلاجة الموتى بالمستشفى": (
        "تم إيداع جثمان المتوفى بثلاجة الموتى بالمستشفى وإثبات ذلك في أوراق المعاملة."
    ),
    "21. عمل خطاب كشف طبي على الجثمان للمتوفين": (
        "تم عمل خطاب كشف طبي على الجثمان للمتوفى وإرفاقه بأوراق المعاملة."
    ),
    "22. حصر وتحريز المتعلقات الشخصية للمتوفى بمحضر رسمي": (
        "تم حصر وتحريز المتعلقات الشخصية للمتوفى بمحضر رسمي وإرفاقه بأوراق المعاملة."
    ),
    "23. إشعار ذوي المتوفى وطلب صك حصر الورثة والوكالة الشرعية": (
        "تم إشعار ذوي المتوفى وطلب صك حصر الورثة والوكالة الشرعية لاستكمال الإجراءات النظامية."
    ),
    "24. إشعار النيابة العامة والجهات المختصة بوقوع حادث وفاة": (
        "تم إشعار النيابة العامة والجهات المختصة بوقوع حادث وفاة واستكمال اللازم نظاماً."
    ),
    "25. إصدار خطاب تسليم الجثمان وتصريح الدفن بعد الكشف الطبي": (
        "تم إصدار خطاب تسليم الجثمان وتصريح الدفن بعد الكشف الطبي."
    ),
    "26. انقضاء الدعوى الجزائية العامة لوفاة المتسبب في الحادث": (
        "تقرر انقضاء الدعوى الجزائية العامة لوفاة المتسبب في الحادث وفق الموجب النظامي."
    ),
    "27. تسليم المركبة لمالكها أو من ينوب عنه نظاماً": (
        "تم تسليم المركبة لمالكها أو من ينوب عنه نظاماً بموجب محضر تسليم رسمي بعد انتهاء المعاينة واستكمال الإجراءات النظامية."
    ),
    "28. تسليم مركبة المتوفى لذويه / الوكيل الشرعي": (
        "تم تسليم مركبة المتوفى لذويه (أو الوكيل الشرعي) بموجب محضر تسليم رسمي بعد انتهاء المعاينة واستكمال الإجراءات النظامية."
    ),
    FLEEING_DEATH_ACTION_KEY: FLEEING_DEATH_ACTION_TEXT,
    "30. تسليم جثمان المتوفى (مقيم/أجنبي) وترحيله إلى بلاده لدفنه": (
        "إيداع جثمان المتوفى ثلاجة الموتى بالمستشفى واستكمال الكشف الطبي الشرعي، "
        "والتنسيق مع سفارة بلاده ووكيله الشرعي لتسليم الجثمان وإصدار خطاب عدم الممانعة "
        "لإنهاء إجراءات شحنه وترحيله إلى بلاده لدفنه هناك بناءً على رغبة ذويه وفق الأنظمة والتعليمات، "
        "مع استيفاء صك حصر الورثة والوكالة الشرعية المصدقة لحفظ الحق الخاص."
    ),
}

FATALITY_ACTION_NUMBERS = set(range(20, 27)) | {30}

def _accident_deaths_count() -> int:
    try:
        return int(st.session_state.get("p1_acc_deaths") or 0)
    except (TypeError, ValueError):
        return 0

def _action_key_number(key) -> int:
    try:
        head = str(key or "").strip().split(".", 1)[0].strip()
        return int(head)
    except (TypeError, ValueError):
        return -1

def pluralize_fatality_action_text(text: str, deaths_count: int = None) -> str:
    """ذكاء لغوي لجمع صياغات بنود الوفيات 20–26 عند عدد الوفيات ≥ 2."""
    if deaths_count is None:
        deaths_count = _accident_deaths_count()
    out = str(text or "")
    if int(deaths_count or 0) < 2:
        return out
    # الأطول أولاً حتى لا يُكسر «جثمان المتوفى» إلى «جثمان المتوفين»
    out = out.replace("جثمان المتوفى", "جثامين المتوفين")
    out = out.replace("للمتوفى", "للمتوفين")
    out = out.replace("المتوفى", "المتوفين")
    return out

def action_scenario_text(key: str, deaths_count: int = None) -> str:
    raw = ACTIONS_SCENARIOS.get(key, "")
    if _action_key_number(key) in FATALITY_ACTION_NUMBERS:
        return pluralize_fatality_action_text(raw, deaths_count)
    return raw


def _normalize_procedure_body(line: str) -> str:
    s = str(line or "").strip()
    s = re.sub(r"^\d+\s*[-–—.)]\s*", "", s).strip()
    return s


def _parse_procedure_bodies(text: str) -> list[str]:
    return [
        body
        for body in (_normalize_procedure_body(raw) for raw in str(text or "").splitlines())
        if body
    ]


def _format_procedure_bodies(bodies: list[str]) -> str:
    lines = []
    seen = set()
    for body in bodies or []:
        clean = _normalize_procedure_body(body)
        if not clean:
            continue
        sig = re.sub(r"\s+", " ", clean)
        if sig in seen:
            continue
        seen.add(sig)
        lines.append(f"{len(lines) + 1}- {clean}")
    return "\n".join(lines)



def _procedures_text_maps() -> tuple[dict, dict, dict]:
    """خرائط كاملة: مفتاح→نص رسمي، نص→مفتاح، رقم→مفتاح."""
    by_key: dict[str, str] = {}
    by_body: dict[str, str] = {}
    by_num: dict[int, str] = {}
    if "ACTIONS_SCENARIOS" not in globals():
        return by_key, by_body, by_num
    deaths_count = _accident_deaths_count()
    for key in ACTIONS_SCENARIOS.keys():
        body = _normalize_procedure_body(action_scenario_text(key, deaths_count))
        if not body:
            continue
        by_key[key] = body
        by_body[body] = key
        num = _action_key_number(key)
        if num >= 0:
            by_num[num] = key
    return by_key, by_body, by_num


def _smart_merge_procedures_text(prev_keys, new_keys, current_text: str) -> str:
    """دمج ذكي مع القفل اليدوي: إضافة/حذف وفق prev_selected_procs مع إعادة ترقيم."""
    by_key, _by_body, _by_num = _procedures_text_maps()
    prev_list = [k for k in (prev_keys or []) if k in by_key]
    new_list = [k for k in (new_keys or []) if k in by_key]
    prev_set = set(prev_list)
    new_set = set(new_list)
    removed = prev_set - new_set
    added = [k for k in new_list if k not in prev_set]
    remove_bodies = {by_key[k] for k in removed if k in by_key}
    kept = [
        body
        for body in _parse_procedure_bodies(current_text)
        if body not in remove_bodies
    ]
    existing = set(kept)
    for key in added:
        body = by_key.get(key) or ""
        if body and body not in existing:
            kept.append(body)
            existing.add(body)
    return _format_procedure_bodies(kept)


def _append_missing_selected_procedures_once() -> bool:
    """إلحاق مرة عند التحميل إن كان الإجراء محدداً ونصّه غير موجود (حتى مع is_manual)."""
    if st.session_state.get("_persisted_actions_locked") or _procedures_is_manual():
        st.session_state["_procedures_once_append_done"] = True
        return False
    if st.session_state.get("_procedures_once_append_done"):
        return False
    st.session_state["_procedures_once_append_done"] = True
    _ensure_procedures_defaults()
    by_key, _by_body, _by_num = _procedures_text_maps()
    selected = [
        key
        for key in (st.session_state.get("selected_actions_multi") or [])
        if key in by_key
    ]
    if not selected:
        st.session_state[PREV_SELECTED_PROCS] = list(selected)
        return False
    current = str(st.session_state.get(SAVED_PROCEDURES_TEXT) or "")
    bodies = _parse_procedure_bodies(current)
    existing = set(bodies)
    changed = False
    for key in selected:
        body = by_key.get(key) or ""
        if body and body not in existing:
            bodies.append(body)
            existing.add(body)
            changed = True
    if changed:
        merged = _format_procedure_bodies(bodies)
        _write_saved_procedures(
            merged,
            mark_manual=True if _procedures_is_manual() else None,
            bump_rev=False,
            sync_widget=True,
        )
    if not st.session_state.get(PREV_SELECTED_PROCS):
        st.session_state[PREV_SELECTED_PROCS] = list(selected)
    if not st.session_state.get(PREV_ACTIONS_SELECTION):
        st.session_state[PREV_ACTIONS_SELECTION] = list(selected)
    return changed


def sync_selected_actions():
    """on_change للقائمة: أعد التوليد فقط عند تغيّر الاختيار الفعلي؛ مع القفل ادمج البنود الجديدة فقط."""
    _ensure_procedures_defaults()
    if isinstance(st.session_state.get("selected_actions_multi"), list):
        st.session_state["_persisted_selected_actions"] = list(st.session_state.get("selected_actions_multi") or [])
    allowed = set(_filter_actions_options_for_case(list(ACTIONS_SCENARIOS.keys()))) if "ACTIONS_SCENARIOS" in globals() else set()
    new_keys = [
        key
        for key in (st.session_state.get("selected_actions_multi") or [])
        if "ACTIONS_SCENARIOS" in globals() and key in ACTIONS_SCENARIOS and key in allowed
    ]
    prev_keys = list(
        st.session_state.get(PREV_ACTIONS_SELECTION)
        or st.session_state.get(PREV_SELECTED_PROCS)
        or []
    )
    if tuple(prev_keys) == tuple(new_keys):
        return
    if _procedures_is_manual():
        current = str(
            st.session_state.get(ACTIONS_FINAL_TEXT)
            or st.session_state.get(SAVED_PROCEDURES_TEXT)
            or ""
        )
        merged = _smart_merge_procedures_text(prev_keys, new_keys, current)
        if merged != current:
            _write_saved_procedures(merged, mark_manual=True, bump_rev=False, sync_widget=True)
    else:
        text = _build_procedures_text_from_selection(new_keys)
        _write_saved_procedures(text, mark_manual=False, bump_rev=False, sync_widget=True)
    st.session_state[PREV_SELECTED_PROCS] = list(new_keys)
    st.session_state[PREV_ACTIONS_SELECTION] = list(new_keys)
    try:
        sync_permanent_form_data(reason="procedures_multiselect")
    except Exception:
        pass

flush_pending_casualty_actions()

if st.session_state.active_tab == MAIN_TAB_OPTIONS[2]:
    # قبل رسم أدوات التبويب 3: أعد حقن المفاتيح الغائبة من الظل
    try:
        reinject_permanent_form_data()
    except Exception:
        pass
    _ensure_tab3_locked_text_defaults()
    try:
        _ensure_liability_ratio_defaults()
    except Exception:
        pass
    if st.session_state.get("acc_how_override"):
        override_text = st.session_state.pop("acc_how_override")
        if not _tab3_text_is_manual("technical_description"):
            kept_override = _extract_marked_block(_read_tab3_saved_text("technical_description"))
            _write_tab3_saved_text(
                "technical_description",
                _upsert_marked_block(override_text, kept_override),
                mark_manual=False,
            )
            _bump_tab3_text_rev("technical_description")
    selected_law_ids = render_traffic_law_engine_ui()
    # نفّذ توليداً معلّقاً من أزرار الإدراج إن تعذّر الاستدعاء المباشر
    if st.session_state.pop("_pending_full_narrative_force", None):
        apply_full_accident_narrative(force=True, selected_article_ids=selected_law_ids)
    generated_fields = generate_accident_report_fields(selected_law_ids)
    # لا تعِد توليد كيفية الوقوع/الرأي إلا عند تغير بصمة المواد/القرائن/النسب
    st.session_state.law_selection_sig = tuple(selected_law_ids)
    content_fp = compute_tab3_content_fingerprint()
    previous_fp = st.session_state.get("tab3_content_fingerprint")
    texts_already = (
        not _is_blank_form_value(_read_tab3_saved_text("technical_description"))
        or not _is_blank_form_value(_read_tab3_saved_text("p1_reasons"))
    )
    blank_unlocked = (
        (
            _is_blank_form_value(_read_tab3_saved_text("technical_description"))
            and not _tab3_text_is_manual("technical_description")
        )
        or (
            _is_blank_form_value(_read_tab3_saved_text("p1_reasons"))
            and not _tab3_text_is_manual("p1_reasons")
            and int(st.session_state.get("p1_ratio") or 0) > 0
        )
        or (
            _is_blank_form_value(_read_tab3_saved_text("p2_reasons"))
            and not _tab3_text_is_manual("p2_reasons")
            and int(st.session_state.get("p2_ratio") or 0) > 0
        )
    )
    should_regen = False
    force_how = False
    if previous_fp is None:
        # أول مرة: لا تستبدل نصوصاً موجودة؛ ولّد فقط إن كانت فارغة ومواد مختارة
        should_regen = (bool(selected_law_ids) and not texts_already) or blank_unlocked
    elif previous_fp != content_fp or blank_unlocked:
        should_regen = True
        # تغيير المواد أو نسب المسؤولية → تحديث فوري يزيل الجملة القديمة العالقة
        try:
            prev_articles, _prev_ev, prev_ratios = previous_fp
            cur_articles, _cur_ev, cur_ratios = content_fp
            force_how = (prev_articles != cur_articles) or (prev_ratios != cur_ratios)
        except Exception:
            force_how = True
    if should_regen:
        if force_how:
            apply_full_accident_narrative(force=True, selected_article_ids=selected_law_ids)
        else:
            _set_tab3_generated_text("technical_description", generated_fields["technicalDraftText"])
        opinion_text = generated_fields.get("legalOpinionText") or ""
        # وزّع النصوص الحرفية على الأطراف المسؤولين فقط (وليس p1 دائماً)
        try:
            _lr = resolve_liability_ratios_from_session(update_widget_state=False)
            _p1r, _p2r = int(_lr[1] or 0), int(_lr[4] or 0)
        except Exception:
            _p1r = int(st.session_state.get("p1_ratio") or 100)
            _p2r = int(st.session_state.get("p2_ratio") or 0)
        if opinion_text:
            if _p1r > 0 and _p2r > 0:
                # مسؤولية مشتركة: أبقِ مواد كل طرف بحسب إسنادها، بلا نسخ النص المدمج على الطرفين
                try:
                    sync_party_conviction_lines_from_selection(selected_law_ids)
                except Exception:
                    pass
            else:
                if _p1r > 0:
                    _set_tab3_generated_text("p1_reasons", opinion_text)
                if _p2r > 0:
                    _set_tab3_generated_text("p2_reasons", opinion_text)
        # نسبة 0% → مسح أسباب ذلك الطرف دائماً (مستقل عن الطرف الآخر)
        _clear_zero_ratio_liability_reasons(_p1r, _p2r)
    # بصمة واحدة فقط — لا تُحدَّث مجدداً بعد محرك القرائن حتى لا تُخفى تغيّراته
    st.session_state.tab3_content_fingerprint = content_fp
    if generated_fields["hasCriminalSuspicion"]:
        st.warning("تشمل المواد المختارة شقاً جنائياً أو شبه جنائي، وتُحال إلى الشرطة أو النيابة.")
    render_video_evidence_engine()

    # بنود إضافية في نتائج الحادث — saved_* مصدر الحقيقة؛ on_change يرقّع النص حتى مع is_manual
    _ensure_results_extras_defaults()
    st.markdown("#### بنود إضافية في نتائج الحادث")
    _ex1, _ex2 = st.columns(2)
    with _ex1:
        st.checkbox(
            "نفوق حيوانات/مواشي أو حيوان أليف",
            key="results_animal_loss_enabled",
            on_change=_on_results_extras_change,
        )
        if st.session_state.get("results_animal_loss_enabled") or st.session_state.get(SAVED_HAS_ANIMALS):
            st.text_input(
                "وصف النفوق (يُدرج بنداً في النتائج):",
                key="results_animal_loss_text",
                placeholder="مثلاً: نفوق رأسي أغنام في موقع الحادث",
                on_change=_on_results_extras_change,
            )
    with _ex2:
        st.checkbox(
            "تلفيات ممتلكات عامة أو خاصة",
            key="results_property_damage_enabled",
            on_change=_on_results_extras_change,
        )
        if st.session_state.get("results_property_damage_enabled") or st.session_state.get(SAVED_HAS_PROP):
            st.text_input(
                "وصف التلفيات (يُدرج بنداً في النتائج):",
                key="results_property_damage_text",
                placeholder="مثلاً: تلفيات عمود إنارة / سياج",
                on_change=_on_results_extras_change,
            )
    # مزامنة الودجات → saved_* ثم ترقيع النص (إن لم يُستدعَ on_change بعد)
    _sync_results_extras_widgets_to_saved()
    patch_saved_results_extras(bump_rev=True)

    # نتائج الحادث من الأطراف/المركبات — لا تُكتب فوق النص إن is_manual
    # (بنود النفوق/التلفيات تُرقَّع أعلاه حتى مع is_manual)
    results_fp = compute_results_data_fingerprint()
    previous_results_fp = st.session_state.get("results_data_fingerprint")
    should_regen_results = (
        previous_results_fp is None
        or previous_results_fp != results_fp
        or _is_blank_form_value(_read_tab3_saved_text("accident_results"))
    )
    if should_regen_results and not _tab3_text_is_manual("accident_results"):
        generated_results = _strip_results_lead_in(build_accident_results_text())
        _set_tab3_generated_text("accident_results", generated_results)
        # ثبّت أجسام البنود الإضافية بعد التوليد الكامل
        if st.session_state.get(SAVED_HAS_ANIMALS):
            st.session_state[_LAST_ANIMAL_RESULT_BODY] = (
                _normalize_result_item_body(st.session_state.get(SAVED_ANIMALS_DESC) or "")
                or RESULTS_ANIMAL_DEFAULT
            )
        if st.session_state.get(SAVED_HAS_PROP):
            st.session_state[_LAST_PROP_RESULT_BODY] = (
                _normalize_result_item_body(st.session_state.get(SAVED_PROP_DESC) or "")
                or RESULTS_PROP_DEFAULT
            )
    elif not _tab3_text_is_manual("accident_results"):
        _cleaned_results = _strip_results_lead_in(_read_tab3_saved_text("accident_results"))
        if _cleaned_results != _read_tab3_saved_text("accident_results"):
            _write_tab3_saved_text("accident_results", _cleaned_results, mark_manual=False)
    st.session_state.results_data_fingerprint = results_fp

    acc_results = render_tab3_locked_text_area(
        "accident_results",
        "نتائج الحادث (معاينة/تعديل يدوي قبل الطباعة)",
        height=110,
    )
    st.markdown("##### خيارات سريعة لصياغة كيفية الوقوع")
    _nq1, _nq2, _nq3 = st.columns(3)
    with _nq1:
        st.selectbox(
            "اتجاه السير",
            options=["", "شمال", "جنوب", "شرق", "غرب", "شمال شرق", "شمال غرب", "جنوب شرق", "جنوب غرب"],
            key="narrative_travel_direction",
        )
    with _nq2:
        st.selectbox(
            "نوع المناورة / التصادم",
            options=[
                "",
                "تصادم خلفي",
                "تصادم جانبي",
                "تصادم أمامي / وجهاً لوجه",
                "انحراف وتغيير مسار",
                "دوران للخلف (يوتيرن)",
                "تجاوز غير نظامي",
                "عدم إعطاء أفضلية",
                "دهس مشاة",
                "اصطدام بجسم ثابت",
                "انقلاب",
            ],
            key="narrative_maneuver_type",
        )
    with _nq3:
        st.selectbox(
            "موضع الاصطدام",
            options=[
                "",
                "اصطدام بالمقدمة",
                "اصطدام بالمؤخرة",
                "اصطدام بالجانب الأيمن",
                "اصطدام بالجانب الأيسر",
                "اصطدام بزاوية أمامية يمنى",
                "اصطدام بزاوية أمامية يسرى",
                "دهس عند ممر المشاة",
                "ارتطام في منتصف التقاطع",
            ],
            key="narrative_impact_point",
        )
    # اقرأ أي بيانات اتجاه/مسار متاحة من الكروكي إن وُجدت
    if not str(st.session_state.get("narrative_travel_direction") or "").strip():
        for _sk in ("sketch_travel_direction", "sketch_direction", "road_direction"):
            _sv = str(st.session_state.get(_sk) or "").strip()
            if _sv:
                st.session_state["narrative_travel_direction"] = _sv
                break
    acc_how = render_tab3_locked_text_area(
        "technical_description",
        "كيفية وقوع الحادث (الصياغة الفنية الدقيقة)",
        height=140,
    )
    if "p1_title_input" not in st.session_state:
        st.session_state.p1_title_input = DEFAULT_REPORT_STATE["p1_title_input"]
    if "p2_custom_title" not in st.session_state:
        st.session_state.p2_custom_title = DEFAULT_REPORT_STATE["p2_custom_title"]
    # لا تزرع نصوصاً افتراضية فوق تفريغ يدوي أو saved_* موجود (حتى لو فارغ)
    if (
        "saved_p1_reasons_text" not in st.session_state
        and "p1_reasons" not in st.session_state
        and not _tab3_text_is_manual("p1_reasons")
        and _is_blank_form_value(_read_tab3_saved_text("p1_reasons"))
    ):
        _write_tab3_saved_text("p1_reasons", "", mark_manual=False)
    if (
        "saved_p2_reasons_text" not in st.session_state
        and "p2_reasons" not in st.session_state
        and not _tab3_text_is_manual("p2_reasons")
        and _is_blank_form_value(_read_tab3_saved_text("p2_reasons"))
    ):
        _write_tab3_saved_text("p2_reasons", "", mark_manual=False)
    # تنظيف مسودات قديمة مرة واحدة لكل جلسة عند الدخول للتبويب
    if not st.session_state.get("_liability_reasons_sanitized_once"):
        try:
            sanitize_and_store_liability_reasons("p1_reasons")
            sanitize_and_store_liability_reasons("p2_reasons")
            st.session_state["_liability_reasons_sanitized_once"] = True
        except Exception:
            pass
    if not isinstance(st.session_state.get("custom_p1_ratio"), int):
        try:
            st.session_state.custom_p1_ratio = int(st.session_state.get("custom_p1_ratio") or 75)
        except (TypeError, ValueError):
            st.session_state.custom_p1_ratio = 75
    _role_titles = refresh_party_role_titles(force=False)
    st.markdown("### ⚖️ الرأي وتوزيع نسب المسؤولية")
    _liability_party_rows = _party_rows_for_liability(st.session_state.get("parties") or [])
    _license_violation_parties = _unqualified_driver_parties(st.session_state.get("parties") or [])
    # استبعاد الراكب/المشاة من قوائم توزيع المسؤولية ومخالفات رخصة القيادة
    if _liability_party_rows:
        _liab_labels = []
        for _idx, p in enumerate(_liability_party_rows, start=1):
            _role_title = (
                st.session_state.get(f"party_role_title_{_idx}")
                or build_driver_party_title(_idx)
                or (p.get("الطرف") or "طرف")
            )
            _liab_labels.append(
                f"{_role_title} — {(p.get('الاسم') or 'بدون اسم')} | {(p.get('التأهيل') or '')}"
            )
        st.caption("أطراف توزيع المسؤولية (السائقون فقط — الراكب/المشاة مستبعدون): " + " · ".join(_liab_labels))
    _expired_license_parties = [p for p in _liability_party_rows if _is_expired_license_driver(p)]
    if _expired_license_parties:
        _exp_labels = [
            f"{(p.get('الطرف') or 'طرف')} — {(p.get('الاسم') or 'سائق')} | رخصة منتهية"
            for p in _expired_license_parties
        ]
        st.info("ملخص السائقين — رخصة منتهية: " + " · ".join(_exp_labels))
    if _license_violation_parties:
        _lic_labels = [
            f"{(p.get('الطرف') or 'طرف')} — {(p.get('الاسم') or 'سائق')}"
            for p in _license_violation_parties
        ]
        st.info("مخالفات رخصة القيادة المحتملة (سائق غير مؤهل فقط): " + " · ".join(_lic_labels))
        # لا تُقترح مادة الرخصة على راكب/مشاة
        _sel = st.session_state.get("selected_articles") or []
        if "art_32" not in _sel:
            st.caption("يمكن إدراج المادة (32) يدوياً للسائق غير المؤهل عند الحاجة.")
        if "art_32" in _sel and "art_77" not in _sel:
            st.caption("إن سمح المالك لغير المرخص بالقيادة، أدرج المادة (77) لتضامن المالك في المسؤولية المادية.")
    _ensure_liability_ratio_defaults()
    ratio_options = _liability_ratio_options_for_current_case()
    _ratio_head_l, _ratio_head_r = st.columns([4, 1.2])
    with _ratio_head_r:
        if st.session_state.get(LIABILITY_RATIO_IS_MANUAL):
            st.caption("🔒 نسبة مثبتة")
        if st.button("استعادة تلقائية", key="restore_auto_liability_ratio", use_container_width=True):
            restore_liability_ratio_automatic()
            st.rerun()
    with _ratio_head_l:
        selected_ratio = st.selectbox(
            "توزيع نسبة الخطأ والمسؤولية (وفق الفقرة 60/2):",
            options=ratio_options,
            key="liability_ratio_select",
            format_func=_fmt_ratio_rtl,
            on_change=_on_liability_ratio_select_change,
        )
    # زامن المحفوظ الدائم دون فرض قفل يدوي إلا إذا كان مثبتاً مسبقاً أو تغيّر الاختيار
    st.session_state[SAVED_LIABILITY_RATIO_SELECT] = selected_ratio
    st.session_state["p1_ratio"], st.session_state["p2_ratio"] = _LIABILITY_RATIO_LOOKUP[selected_ratio]
    p1_ratio, p2_ratio = _LIABILITY_RATIO_LOOKUP[selected_ratio]
    p1_ratio = int(p1_ratio)
    p2_ratio = int(p2_ratio)
    st.session_state["p1_ratio"] = p1_ratio
    st.session_state["p2_ratio"] = p2_ratio
    _p2_driver_title = (
        (_role_titles or {}).get(2)
        or st.session_state.get("party_role_title_2")
        or build_driver_party_title(2)
    )
    c_t1, c_t2 = st.columns(2)
    with c_t1:
        p1_title = st.text_input(
            "صفة الطرف الأول في التقرير:",
            key="p1_title_input"
        )
    with c_t2:
        p2_role_options = [
            _p2_driver_title,
            "عابر الطريق (المشاة)",
            "قائد الدراجة النارية / الهوائية",
            "تحديد صفة مخصصة",
        ]
        # ترحيل القيمة القديمة لصفة الطرف الثاني إلى الصيغة الجديدة باسم السائق
        _cur_p2 = str(st.session_state.get("p2_role_select") or "")
        if _cur_p2 not in p2_role_options:
            if _is_auto_managed_party_title(_cur_p2, 2) or _cur_p2.startswith("قائد المركبة الثانية"):
                st.session_state.p2_role_select = _p2_driver_title
            else:
                st.session_state.p2_role_select = p2_role_options[0]
        p2_role_type = st.selectbox(
            "نوع وصفة الطرف الثاني:",
            options=p2_role_options,
            key="p2_role_select"
        )
        if p2_role_type == "تحديد صفة مخصصة":
            p2_title = st.text_input(
                "اكتب صفة الطرف الثاني:",
                key="p2_custom_title"
            )
        else:
            p2_title = p2_role_type
        st.session_state["p2_title"] = p2_title
    # عند 0% امسح أسباب ذلك الطرف فوراً من الحقل ومن A4
    _clear_zero_ratio_liability_reasons(p1_ratio, p2_ratio)
    try:
        _sync_expired_license_reasons(p1_ratio, p2_ratio)
    except Exception:
        pass
    try:
        _sync_speed_violation_reasons(p1_ratio, p2_ratio)
    except Exception:
        pass
    try:
        _sync_insurance_8c_reasons(p1_ratio, p2_ratio)
    except Exception:
        pass
    if p1_ratio > 0:
        p1_reasons = render_tab3_locked_text_area(
            "p1_reasons",
            f"المواد النظامية وأسباب إدانة {p1_title} ({p1_ratio}%) — (كل سبب في سطر جديد):",
            height=110,
        )
    else:
        p1_reasons = ""
    if p2_ratio > 0:
        p2_reasons = render_tab3_locked_text_area(
            "p2_reasons",
            f"المواد النظامية وأسباب إدانة {p2_title} ({p2_ratio}%) — (كل سبب في سطر جديد):",
            height=110,
        )
    else:
        p2_reasons = ""
    _render_speed_taaddi_card()
    liability_html = _refresh_saved_opinion_text(
        build_liability_section_html(
            p1_title=p1_title,
            p1_ratio=p1_ratio,
            p1_reasons=p1_reasons,
            p2_title=p2_title,
            p2_ratio=p2_ratio,
            p2_reasons=p2_reasons,
        )
    )
    st.session_state.tab3_content_fingerprint = compute_tab3_content_fingerprint()
    try:
        sync_permanent_form_data(reason="tab3_liability")
    except Exception:
        pass
if st.session_state.active_tab == MAIN_TAB_OPTIONS[2]:
    st.markdown(
        "<hr style='border:0;height:1px;background:linear-gradient(90deg,transparent,#7dd3fc,transparent);margin:22px 0 14px 0;'>",
        unsafe_allow_html=True,
    )
    st.markdown("### 📋 التصنيف والحقوق والإجراءات المتخذة (الصفحة 3)")
    accident_nature_options = [
        "حادث مروري اعتيادي (تلفيات مادية)",
        "حادث مروري جسيم (إصابات)",
        "حادث مروري جسيم (وفاة)",
        "حادث دهس (مشاة)",
        "حادث مفرد لطرف واحد (انقلاب / ارتطام بثابت)",
        "حادث ارتطام بحيوان سائب",
        "حادث مصحوب بهروب من الموقع",
        "حادث مصحوب بشبهة جنائية / حالة غير طبيعية",
        "تحديد تصنيف مخصص",
    ]
    rights_options = list(RIGHTS_STATUS_OPTIONS)
    _restore_persisted_tab_fields()
    _held_nature = str(st.session_state.get(PERSISTED_ACCIDENT_CLASSIFICATION) or "")
    if st.session_state.get("acc_nature_sel") not in accident_nature_options:
        st.session_state.acc_nature_sel = _held_nature if _held_nature in accident_nature_options else accident_nature_options[0]
    if "acc_nature_custom" not in st.session_state:
        st.session_state.acc_nature_custom = "حادث مروري اعتيادي"
    _held_rights = str(st.session_state.get(PERSISTED_RIGHTS_STATUS) or "")
    if st.session_state.get("rights_sel") not in rights_options:
        st.session_state.rights_sel = _held_rights if _held_rights in rights_options else rights_options[0]
    if "rights_custom" not in st.session_state:
        st.session_state.rights_custom = ""
    _actions_locked = _actions_text_is_locked()
    if not isinstance(st.session_state.get("selected_actions_multi"), list):
        _held_actions = st.session_state.get(PERSISTED_SELECTED_ACTIONS)
        if isinstance(_held_actions, list):
            st.session_state.selected_actions_multi = list(_held_actions)
        elif _actions_locked:
            st.session_state.selected_actions_multi = []
        else:
            st.session_state.selected_actions_multi = ["1. صلح وتنازل ميداني نهائي"]
    _actions_options_for_case = _filter_actions_options_for_case(list(ACTIONS_SCENARIOS.keys()))
    _actions_options_set = set(_actions_options_for_case)
    _prev_selected_actions = list(st.session_state.selected_actions_multi)
    st.session_state.selected_actions_multi = [
        key
        for key in st.session_state.selected_actions_multi
        if key in ACTIONS_SCENARIOS and key in _actions_options_set
    ]
    # إن حُذفت 27/28 لعدم وجود مركبة قابلة للتسليم — أعد توليد النص غير اليدوي فقط عند تغيّر الاختيار
    if (
        _prev_selected_actions != st.session_state.selected_actions_multi
        and not _actions_locked
    ):
        _write_saved_procedures(
            _build_procedures_text_from_selection(st.session_state.selected_actions_multi),
            mark_manual=False,
            bump_rev=False,
            sync_widget=True,
        )
        st.session_state[PREV_SELECTED_PROCS] = list(st.session_state.selected_actions_multi)
        st.session_state[PREV_ACTIONS_SELECTION] = list(st.session_state.selected_actions_multi)
    _ensure_procedures_defaults()
    if _actions_locked:
        _held_actions_text = st.session_state.get(PERSISTED_ACTIONS_FINAL_TEXT)
        if _held_actions_text is not None and ACTIONS_TEXTAREA_WIDGET not in st.session_state:
            st.session_state[ACTIONS_FINAL_TEXT] = str(_held_actions_text)
            st.session_state[SAVED_PROCEDURES_TEXT] = str(_held_actions_text)
            st.session_state[ACTIONS_TEXTAREA_WIDGET] = str(_held_actions_text)
    elif _is_blank_form_value(st.session_state.get(ACTIONS_FINAL_TEXT)) and _is_blank_form_value(
        st.session_state.get(SAVED_PROCEDURES_TEXT)
    ):
        seed = _build_procedures_text_from_selection()
        if not seed:
            seed = f"1- {ACTIONS_SCENARIOS['1. صلح وتنازل ميداني نهائي']}"
        _write_saved_procedures(seed, mark_manual=False, bump_rev=False, sync_widget=True)
        _sel = [
            key
            for key in (st.session_state.get("selected_actions_multi") or [])
            if key in ACTIONS_SCENARIOS
        ]
        st.session_state[PREV_SELECTED_PROCS] = list(_sel)
        st.session_state[PREV_ACTIONS_SELECTION] = list(_sel)
    # إن كان 27/28 (أو غيرهما) محدداً ونصّه غائب — ألحق مرة حتى مع القفل اليدوي
    _append_missing_selected_procedures_once()
    if not st.session_state.get(PREV_ACTIONS_SELECTION):
        _sel = [
            key
            for key in (st.session_state.get("selected_actions_multi") or [])
            if key in ACTIONS_SCENARIOS
        ]
        st.session_state[PREV_SELECTED_PROCS] = list(_sel)
        st.session_state[PREV_ACTIONS_SELECTION] = list(_sel)

    def _on_acc_nature_sel_change() -> None:
        selected = str(st.session_state.get("acc_nature_sel") or "")
        if selected == "تحديد تصنيف مخصص":
            custom = str(st.session_state.get("acc_nature_custom") or "").strip()
            st.session_state["accident_nature"] = custom or selected
        else:
            st.session_state["accident_nature"] = selected
        st.session_state[PERSISTED_ACCIDENT_CLASSIFICATION] = str(st.session_state.get("accident_nature") or selected)
        try:
            sync_permanent_form_data(reason="acc_nature_sel")
        except Exception:
            pass

    def _on_rights_sel_change() -> None:
        selected = str(st.session_state.get("rights_sel") or "")
        if selected == RIGHTS_CUSTOM_OPTION:
            custom = str(st.session_state.get("rights_custom") or "").strip()
            st.session_state["rights_status"] = custom
        else:
            st.session_state["rights_status"] = selected
        st.session_state[PERSISTED_RIGHTS_STATUS] = str(st.session_state.get("rights_status") or selected)
        try:
            sync_permanent_form_data(reason="rights_sel")
        except Exception:
            pass

    def _on_rights_custom_change() -> None:
        if str(st.session_state.get("rights_sel") or "") == RIGHTS_CUSTOM_OPTION:
            st.session_state["rights_status"] = str(
                st.session_state.get("rights_custom") or ""
            ).strip()
            st.session_state[PERSISTED_RIGHTS_STATUS] = st.session_state["rights_status"]
            try:
                sync_permanent_form_data(reason="rights_custom")
            except Exception:
                pass

    col_p3_1, col_p3_2 = st.columns(2)
    with col_p3_1:
        selected_nature = st.selectbox(
            "طبيعة وتصنيف الحادث:",
            options=accident_nature_options,
            key="acc_nature_sel",
            on_change=_on_acc_nature_sel_change,
        )
        if selected_nature == "تحديد تصنيف مخصص":
            accident_nature_val = st.text_input(
                "اكتب طبيعة وتصنيف الحادث:",
                key="acc_nature_custom"
            )
        else:
            accident_nature_val = selected_nature
    with col_p3_2:
        selected_rights = st.selectbox(
            "الحقوق الخاصة والعامة:",
            options=rights_options,
            key="rights_sel",
            on_change=_on_rights_sel_change,
        )
        if selected_rights == RIGHTS_CUSTOM_OPTION:
            rights_status_val = st.text_input(
                "اكتب حالة الحقوق الخاصة والعامة:",
                key="rights_custom",
                on_change=_on_rights_custom_change,
            )
        else:
            rights_status_val = selected_rights
    st.session_state["accident_nature"] = str(accident_nature_val or "")
    # اطبع حرفياً الخيار المختار (بما فيه انقضاء الحق العام لوفاة المتسبب)
    st.session_state["rights_status"] = str(rights_status_val or "")
    st.session_state[PERSISTED_ACCIDENT_CLASSIFICATION] = st.session_state["accident_nature"]
    st.session_state[PERSISTED_RIGHTS_STATUS] = st.session_state["rights_status"]
    if isinstance(st.session_state.get("selected_actions_multi"), list):
        st.session_state[PERSISTED_SELECTED_ACTIONS] = list(st.session_state.get("selected_actions_multi") or [])
    try:
        sync_permanent_form_data(reason="tab3_rights")
    except Exception:
        pass
    # إعادة التوليد من القائمة فقط عبر on_change — لا تُفرض عند تغيّر عدد الوفيات هنا
    # أخفِ 27/28 عند غياب أطراف قابلة لتسليم مركبة (مشاة/هارب مجهول فقط)
    st.multiselect(
        "اختر إجراءً واحداً أو ادمج عدة إجراءات معاً (تُرقّم تلقائياً بالأسفل):",
        options=_actions_options_for_case,
        key="selected_actions_multi",
        on_change=sync_selected_actions,
    )
    # تهيئة الودجت الثابت من النص المعتمد قبل الرسم (بدون value=)
    _canonical_actions = str(
        st.session_state.get(ACTIONS_FINAL_TEXT)
        or st.session_state.get(SAVED_PROCEDURES_TEXT)
        or ""
    )
    if ACTIONS_TEXTAREA_WIDGET not in st.session_state:
        st.session_state[ACTIONS_TEXTAREA_WIDGET] = _canonical_actions
    _proc_head_l, _proc_head_r = st.columns([3.2, 2.2])
    with _proc_head_r:
        if _procedures_is_manual():
            st.caption("🔒 تعديل يدوي محفوظ")
        _btn_save, _btn_restore = st.columns(2)
        with _btn_save:
            st.button(
                "حفظ النص",
                key="procedures_save_btn",
                use_container_width=True,
                on_click=_on_actions_save_click,
            )
        with _btn_restore:
            st.button(
                "استعادة القالب التلقائي",
                key="procedures_restore_btn",
                use_container_width=True,
                on_click=_on_actions_restore_click,
            )
        if st.session_state.pop("_actions_save_toast", None):
            try:
                st.toast("✅ تم حفظ نص الإجراءات المتخذة واعتماده في التقرير المطبوع")
            except Exception:
                st.success("✅ تم حفظ نص الإجراءات المتخذة واعتماده في التقرير المطبوع")
    with _proc_head_l:
        st.caption("النص النهائي لـ (الإجراءات المتخذة) — احفظ بعد التعديل اليدوي")

    actions_taken_raw = st.text_area(
        "النص النهائي لـ (الإجراءات المتخذة) في التقرير — يمكنك التعديل أو إضافة تفاصيل (مثل نوع العهدة أو اسم المستشفى):",
        height=120,
        key=ACTIONS_TEXTAREA_WIDGET,
        on_change=_on_actions_textarea_change,
    )
    # ثبّت النص المعتمد من الودجت قبل بناء HTML الطباعة
    _sync_actions_widget_into_final(lock_if_changed=_procedures_is_manual())
    final_actions_html = build_final_actions_html(
        st.session_state.get(ACTIONS_FINAL_TEXT)
        or st.session_state.get(SAVED_PROCEDURES_TEXT)
        or ""
    )
    st.session_state["final_actions_html"] = final_actions_html
    accident_nature = str(st.session_state.get("accident_nature") or accident_nature_val or "")
    rights_status = str(st.session_state.get("rights_status") or rights_status_val or "")
    if "جنائي" in accident_nature:
        st.markdown("#### 🚨 تفاصيل الشق الجنائي والأمني")
        col1, col2 = st.columns(2)
        with col1:
            participating_agency = st.text_input(
                "الجهة الأمنية المباشرة (مثل: الأفواج الأمنية / الدوريات):",
                placeholder="مثال: سرية المهام - الفوج الأول",
                key="criminal_participating_agency",
            )
            escaped_vehicles = st.text_input(
                "بيانات المركبات الهاربة أو المعترضة (إن وجدت):",
                key="criminal_escaped_vehicles",
            )
        with col2:
            shots_fired = st.selectbox(
                "هل تم إطلاق نار أثناء المطاردة؟",
                ["لا", "نعم - طلقات تحذيرية فقط", "نعم - طلقات تحذيرية ومباشرة لإعطاب المركبة"],
                key="criminal_shots_fired",
            )
            contraband_found = st.selectbox(
                "نتيجة تفتيش المركبة:",
                ["لم يتم العثور على ممنوعات", "تم العثور على ممنوعات (يرفق بمحضر الضبط)"],
                key="criminal_contraband_found",
            )
    else:
        participating_agency = str(st.session_state.get("criminal_participating_agency") or "")
        escaped_vehicles = str(st.session_state.get("criminal_escaped_vehicles") or "")
        shots_fired = str(st.session_state.get("criminal_shots_fired") or "")
        contraband_found = str(st.session_state.get("criminal_contraband_found") or "")
    try:
        sync_permanent_form_data(reason="tab3_actions")
    except Exception:
        pass
_SKETCH_ATTACH_LABEL = "✅ إرفاق صفحة الكروكي"
_SKETCH_OMIT_LABEL = "❌ حذف صفحة الكروكي - حادث قديم"

def _on_sketch_choice_tab4():
    # عند اختيار حذف صفحة الكروكي لحادث قديم: تخطّي بناء sketch_page_html نهائياً
    st.session_state.include_sketch = st.session_state.get("include_sketch_choice_tab4") == _SKETCH_ATTACH_LABEL
    if not st.session_state.include_sketch:
        st.session_state["_omit_sketch_page"] = True
    else:
        st.session_state.pop("_omit_sketch_page", None)

def _on_sketch_choice_tab5():
    # عند اختيار حذف صفحة الكروكي لحادث قديم: تخطّي بناء sketch_page_html نهائياً
    st.session_state.include_sketch = st.session_state.get("include_sketch_choice_tab5") == _SKETCH_ATTACH_LABEL
    if not st.session_state.include_sketch:
        st.session_state["_omit_sketch_page"] = True
    else:
        st.session_state.pop("_omit_sketch_page", None)

def _sketch_availability_control(widget_key, on_change):
    """مفتاح الواجهة مستقل عن include_sketch؛ تُحدَّث القيمة الدائمة عبر on_change فقط."""
    if not isinstance(st.session_state.get("include_sketch"), bool):
        st.session_state.include_sketch = True
    selected = _SKETCH_ATTACH_LABEL if st.session_state.include_sketch else _SKETCH_OMIT_LABEL
    # مزامنة مفتاح الواجهة قبل الرسم فقط (لا بعده)
    if st.session_state.get(widget_key) not in (_SKETCH_ATTACH_LABEL, _SKETCH_OMIT_LABEL):
        st.session_state[widget_key] = selected
    elif st.session_state.get(widget_key) != selected and st.session_state.get("_force_sketch_choice_sync"):
        st.session_state[widget_key] = selected
        st.session_state.pop("_force_sketch_choice_sync", None)
    st.radio(
        "حالة الرسم الكروكي في التقرير",
        (_SKETCH_ATTACH_LABEL, _SKETCH_OMIT_LABEL),
        key=widget_key,
        on_change=on_change,
        horizontal=True,
    )
    # لا تسند إلى session_state[widget_key] بعد الرسم — حدّث البيانات فقط
    st.session_state.include_sketch = st.session_state.get(widget_key) == _SKETCH_ATTACH_LABEL

# استرجاع الكروكي/الجوي عند كل تشغيل بعد تعريف الدوال — لا تُمسَح عند مغادرة التبويب
try:
    _load_remembered_sketch()
except Exception:
    pass
try:
    _load_remembered_aerial()
except Exception:
    pass
# لا ensure_media_every_cycle هنا — يمنع قراءة pickle الثقيلة وإعادة صور محذوفة من القرص
# تصفير ذاكرة المتصفح للكروكي فقط عند «حادث جديد»
if st.session_state.pop("_BAYYINAH_CLEAR_BROWSER_SKETCH_", None):
    st.components.v1.html(
        """
<script>
(function(){
  try {
    var p = window.parent;
    if (p) {
      p.__BAYYINAH_SKETCH_STATE__ = { asphalt: null, aerial: null, clearedAt: Date.now() };
      try { p.localStorage.removeItem("bayyinah_asphalt_editor"); } catch (e1) {}
      try { p.localStorage.removeItem("bayyinah_aerial_editor"); } catch (e2) {}
    }
    try {
      indexedDB.deleteDatabase("BayyinahPersistDB");
    } catch (e3) {}
  } catch (err) {}
})();
</script>
        """,
        height=0,
    )

_ASPHALT_COMP_DIR = Path(__file__).resolve().parent / "asphalt_studio_component"
_asphalt_studio_component = components.declare_component(
    "asphalt_sketch_studio",
    path=str(_ASPHALT_COMP_DIR),
)
_SATELLITE_COMP_DIR = Path(__file__).resolve().parent / "satellite_studio_component"
_satellite_studio_component = components.declare_component(
    "satellite_tactical_studio",
    path=str(_SATELLITE_COMP_DIR),
)

def _store_committed_sketch(data_uri: str, sketch_image_state_key: str):
    image = str(data_uri or "").strip()
    if not image.startswith("data:image/"):
        return
    st.session_state[sketch_image_state_key] = image
    st.session_state[SKETCH_DATA_URL_KEY] = image
    _remember_sketch_data_url(image, SKETCH_DATA_URL_KEY)

_LAYOUT_DUAL = "🖥️ عرض مزدوج: الكروكي التفاعلي وبجانبه خريطة التصوير الجوي"
_LAYOUT_SKETCH = "🛣️ الكروكي التفاعلي بعرض كامل"
_LAYOUT_SAT = "🛰️ خريطة التصوير الجوي بعرض كامل"

def _accept_asphalt_commit(sketch_image_state_key: str, default_loc: str):
    saved_state = st.session_state.get("_saved_asphalt_state")
    result = _asphalt_studio_component(
        default_loc=default_loc,
        saved_state=saved_state,
        key="bayyinah_asphalt_studio_v2",
        default=None,
    )
    if isinstance(result, dict) and result.get("image"):
        last_ts = st.session_state.get("_last_sketch_commit_ts")
        if result.get("ts") != last_ts:
            st.session_state["_last_sketch_commit_ts"] = result.get("ts")
            _store_committed_sketch(result["image"], sketch_image_state_key)
            committed_state = result.get("state") if isinstance(result.get("state"), dict) else {}
            if committed_state.get("fallMeters") is None and isinstance(saved_state, dict) and saved_state.get("fallMeters") is not None:
                committed_state["fallMeters"] = saved_state.get("fallMeters")
            st.session_state["_saved_asphalt_state"] = committed_state
            st.session_state["saved_asphalt_state"] = committed_state
            try:
                _sync_sketch_legend_from_asphalt_items(committed_state, key_prefix="legend_key_")
            except Exception:
                pass
            try:
                import bayyinah_persistence as _bp
                _bp.save_full_workspace(reason="sketch_commit")
            except Exception:
                pass
            st.toast("✅ تم اعتماد الكروكي في تقرير A4 بنجاح!")

def _normalize_satellite_state(raw_state):
    state = dict(raw_state) if isinstance(raw_state, dict) else {}
    center = state.get("center")
    lat = state.get("lat")
    lng = state.get("lng")
    if isinstance(center, (list, tuple)) and len(center) >= 2:
        try:
            lat = float(center[0]) if lat is None else float(lat)
            lng = float(center[1]) if lng is None else float(lng)
        except (TypeError, ValueError):
            pass
    elif lat is not None and lng is not None:
        try:
            state["center"] = [float(lat), float(lng)]
            lat, lng = float(lat), float(lng)
        except (TypeError, ValueError):
            pass
    if lat is not None and lng is not None:
        state["lat"] = lat
        state["lng"] = lng
        state["center"] = [lat, lng]
    try:
        state["zoom"] = int(state.get("zoom") or 18)
    except (TypeError, ValueError):
        state["zoom"] = 18
    if not isinstance(state.get("shapes"), list):
        state["shapes"] = []
    provider = str(state.get("provider") or state.get("tileProvider") or "google").strip().lower()
    state["provider"] = "esri" if provider == "esri" else "google"
    state["labelsVisible"] = bool(state.get("labelsVisible", True))
    return state

def _normalize_report_media_mode(mode) -> str:
    text = str(mode or "").strip()
    return text if text in REPORT_MEDIA_OPTIONS else "كلاهما"

def _persist_report_media_mode_disk(mode: str):
    mode = _normalize_report_media_mode(mode)
    try:
        SAVED_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        REPORT_MEDIA_MODE_PATH.write_text(mode, encoding="utf-8")
        if AERIAL_STATE_PATH.is_file():
            try:
                meta = json.loads(AERIAL_STATE_PATH.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, TypeError):
                meta = {}
            if isinstance(meta, dict):
                meta["report_media_mode"] = mode
                AERIAL_STATE_PATH.write_text(
                    json.dumps(meta, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
    except OSError:
        pass

def _sync_include_flags_from_media_mode(mode: str):
    mode = _normalize_report_media_mode(mode)
    if mode == "كروكي فقط":
        st.session_state["include_sketch"] = True
        st.session_state["include_aerial"] = False
    elif mode == "جوي فقط":
        st.session_state["include_sketch"] = False
        st.session_state["include_aerial"] = True
    else:
        st.session_state["include_sketch"] = True
        st.session_state["include_aerial"] = True
    return mode

def _sync_report_media_mode_from_flags():
    include_sketch = bool(st.session_state.get("include_sketch", True))
    include_aerial = bool(st.session_state.get("include_aerial", True))
    mode = st.session_state.get(REPORT_MEDIA_MODE_KEY)
    if mode not in REPORT_MEDIA_OPTIONS:
        if include_sketch and include_aerial:
            mode = "كلاهما"
        elif include_aerial and not include_sketch:
            mode = "جوي فقط"
        else:
            mode = "كروكي فقط"
        st.session_state[REPORT_MEDIA_MODE_KEY] = mode
        _persist_report_media_mode_disk(mode)
    return mode

def _apply_report_media_mode(mode: str, *, refresh_ui: bool = False):
    """تحديث قيمة البيانات فقط (ليس مفتاح الواجهة). عند التغيير البرمجي: pop للـ UI ثم rerun."""
    mode = _sync_include_flags_from_media_mode(mode)
    st.session_state[REPORT_MEDIA_MODE_KEY] = mode
    _persist_report_media_mode_disk(mode)
    if refresh_ui:
        st.session_state.pop(REPORT_MEDIA_MODE_UI_KEY, None)

def _on_report_media_mode_ui_change():
    choice = st.session_state.get(REPORT_MEDIA_MODE_UI_KEY)
    _apply_report_media_mode(choice, refresh_ui=False)

def _render_report_media_mode_control():
    """راديو بواجهة مستقلة عن مفتاح الحفظ الدائم لتفادي StreamlitWidgetAlreadyInstantiatedError."""
    _sync_report_media_mode_from_flags()
    current = _normalize_report_media_mode(st.session_state.get(REPORT_MEDIA_MODE_KEY))
    st.session_state[REPORT_MEDIA_MODE_KEY] = current
    # تهيئة مفتاح الواجهة قبل الرسم فقط إن كان غائباً/غير صالح (لا تعدّله بعد الرسم)
    if st.session_state.get(REPORT_MEDIA_MODE_UI_KEY) not in REPORT_MEDIA_OPTIONS:
        st.session_state[REPORT_MEDIA_MODE_UI_KEY] = current
    st.radio(
        "محتوى التقرير المعتمد",
        options=list(REPORT_MEDIA_OPTIONS),
        horizontal=True,
        key=REPORT_MEDIA_MODE_UI_KEY,
        on_change=_on_report_media_mode_ui_change,
    )
    # مزامنة الأعلام من القيمة المحفوظة دون الكتابة على مفتاح الواجهة
    _sync_include_flags_from_media_mode(st.session_state.get(REPORT_MEDIA_MODE_KEY))

def _render_aerial_reference():
    saved_state = _normalize_satellite_state(
        st.session_state.get("_saved_satellite_state") or st.session_state.get("saved_satellite_state")
    )
    sat_result = _satellite_studio_component(
        saved_sat_state=saved_state or None,
        key="bayyinah_satellite_studio_v1",
        default=None,
    )
    if isinstance(sat_result, dict) and str(sat_result.get("image") or "").startswith("data:image/"):
        last_ts = st.session_state.get("_last_aerial_commit_ts")
        if sat_result.get("ts") != last_ts:
            st.session_state["_last_aerial_commit_ts"] = sat_result.get("ts")
            map_state = _normalize_satellite_state(sat_result.get("state"))
            # حفظ فوري دائم عند الاعتماد (نفس أسلوب الكروكي)
            _remember_aerial_data_url(sat_result["image"], map_state)
            try:
                import bayyinah_persistence as _bp
                _bp.save_full_workspace(reason="aerial_commit")
            except Exception:
                pass
            if st.session_state.get(REPORT_MEDIA_MODE_KEY) == "كروكي فقط":
                _apply_report_media_mode("كلاهما", refresh_ui=True)
                st.toast("✅ تم اعتماد التصوير الجوي في تقرير A4 بنجاح!")
                st.rerun()
            st.session_state["include_aerial"] = True
            st.toast("✅ تم اعتماد التصوير الجوي في تقرير A4 بنجاح!")
    aerial_preview = str(st.session_state.get("aerial_sketch_data_url") or "").strip()
    if aerial_preview.startswith("data:image/"):
        st.success("✅ التصوير الجوي محفوظ ومعتمد في التقرير")
        try:
            st.image(
                base64.b64decode(aerial_preview.split(",", 1)[-1]),
                width=280,
                alt="لقطة التصوير الجوي المعتمدة في التقرير",
            )
        except Exception:
            pass
        if st.button("🗑️ حذف التصوير الجوي المعتمد", key="_remove_aerial_sketch"):
            _clear_remembered_aerial()
            # بعد حذف الجوي: إن كان الوضع «جوي فقط» ارجع لـ «كروكي فقط»
            if st.session_state.get(REPORT_MEDIA_MODE_KEY) == "جوي فقط":
                _apply_report_media_mode("كروكي فقط", refresh_ui=True)
            st.rerun()

def render_interactive_asphalt_studio(
    sketch_image_state_key: str = "sketch_data_url",
    location_state_key: str = "p1_acc_location",
):
    """استوديو كروكي أسفلتي مع خريطة التصوير الجوي بجانبه عند الحاجة."""
    default_loc = str(st.session_state.get(location_state_key, "") or "").strip()
    mode_sel = st.session_state.get("_studio_layout_mode") or _LAYOUT_DUAL
    show_sketch = mode_sel != _LAYOUT_SAT
    show_sat = mode_sel != _LAYOUT_SKETCH
    if show_sketch and show_sat:
        col_sketch, col_sat = st.columns([1.35, 1], gap="medium")
        with col_sketch:
            _accept_asphalt_commit(sketch_image_state_key, default_loc)
        with col_sat:
            _render_aerial_reference()
    elif show_sketch:
        _accept_asphalt_commit(sketch_image_state_key, default_loc)
    else:
        _render_aerial_reference()
    preview = str(st.session_state.get(sketch_image_state_key) or st.session_state.get(SKETCH_DATA_URL_KEY) or "")
    if preview.startswith("data:image/"):
        with st.expander("👁️ معاينة الكروكي المعتمد حالياً في ورقة الطباعة A4", expanded=False):
            encoded = preview.split(",", 1)[-1]
            st.image(
                base64.b64decode(encoded),
                use_container_width=True,
                alt="معاينة الكروكي المعتمد في ورقة الطباعة",
            )

if st.session_state.active_tab == MAIN_TAB_OPTIONS[1]:
    _load_remembered_sketch()
    _load_remembered_aerial()
    col_sketch_state, col_media, col_layout, col_place = st.columns([1.0, 1.1, 1.5, 1.0])
    with col_sketch_state:
        _sketch_availability_control("include_sketch_choice_tab4", _on_sketch_choice_tab4)
    with col_media:
        _render_report_media_mode_control()
    with col_layout:
        st.radio(
            "نمط عرض التخطيط",
            options=[_LAYOUT_DUAL, _LAYOUT_SKETCH, _LAYOUT_SAT],
            horizontal=True,
            key="_studio_layout_mode",
        )
        # مفتاح مختلف عن مفتاح الواجهة — آمن بعد الرسم
        st.session_state["studio_layout_mode"] = st.session_state.get("_studio_layout_mode")
    with col_place:
        aerial_place_choice = st.radio(
            "موضع لقطة التصوير الجوي",
            ["أسفل الكروكي", "بجانب الكروكي"],
            horizontal=True,
            key="aerial_place_choice",
        )
        # مفتاح مختلف عن مفتاح الواجهة — آمن بعد الرسم
        st.session_state["aerial_place"] = "beside" if str(aerial_place_choice).startswith("بجانب") else "below"
    render_interactive_asphalt_studio(
        sketch_image_state_key="sketch_data_url",
        location_state_key="p1_acc_location",
    )
    if "sketch_road_name" not in st.session_state:
        st.session_state["sketch_road_name"] = str(_read_core_accident_value("p1_acc_location") or "")
    road_name_sign = st.text_input("اسم الطريق الرئيسي", key="sketch_road_name")
    render_compact_sketch_legends(key_prefix="legend_key_")
    legend_keys = [str(st.session_state.get(f"legend_key_{index}") or "") for index in range(1, 11)]

MAX_ACCIDENT_PHOTOS = 50
GALLERY_IMAGE_MAX_EDGE = 1400
GALLERY_IMAGE_JPEG_QUALITY = 78

def _gallery_file_fingerprint(uploaded_file) -> str:
    """بصمة ثابتة للملف (اسم + حجم) لربط نتيجة الضغط في الجلسة."""
    name = str(getattr(uploaded_file, "name", "") or "")
    size = getattr(uploaded_file, "size", None)
    if size is None:
        try:
            pos = uploaded_file.tell()
            uploaded_file.seek(0, os.SEEK_END)
            size = uploaded_file.tell()
            uploaded_file.seek(pos)
        except Exception:
            size = 0
    return f"{name}_{size}"

def convert_gallery_image(uploaded_file, cache_key: str | None = None):
    """ضغط مرة واحدة لكل صورة جديدة: EXIF + أقصى بُعد 1400px + JPEG 78% ثم Base64 في session_state."""
    key = cache_key or _gallery_file_fingerprint(uploaded_file)
    cache = st.session_state.setdefault("_gallery_b64_cache", {})
    cached = cache.get(key)
    if isinstance(cached, str) and cached.startswith("data:image/"):
        return cached
    try:
        uploaded_file.seek(0)
        with Image.open(uploaded_file) as source:
            image = ImageOps.exif_transpose(source)
            image = image.convert("RGB")
            width, height = image.size
            edge = int(GALLERY_IMAGE_MAX_EDGE)
            if width > edge or height > edge:
                image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            image.save(
                buffer,
                format="JPEG",
                quality=int(GALLERY_IMAGE_JPEG_QUALITY),
                optimize=True,
            )
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        result = f"data:image/jpeg;base64,{encoded}"
        cache[key] = result
        # حافظ على حجم الكاش ضمن الحد الأقصى للصور
        if len(cache) > MAX_ACCIDENT_PHOTOS * 2:
            overflow = list(cache.keys())[:-MAX_ACCIDENT_PHOTOS]
            for stale in overflow:
                cache.pop(stale, None)
        return result
    except Exception:
        return None

def build_official_page_footer_html(dept_region: str, dept_section: str) -> str:
    """توليد تذييل رسمي بخطين متوازيين في أسفل كل صفحة A4 مرتبط بإعدادات الإدارة والقسم."""
    region_clean = html.escape(str(dept_region or "").strip())
    section_clean = html.escape(str(dept_section or "").strip())
    if region_clean and section_clean:
        right_txt = region_clean
        center_txt = "الإدارة العامة للمرور"
        left_txt = section_clean
    elif region_clean or section_clean:
        right_txt = "الإدارة العامة للمرور"
        center_txt = "تقرير حادث مروري رسمي"
        left_txt = region_clean or section_clean
    else:
        right_txt = "الإدارة العامة للمرور"
        center_txt = "تقرير حادث مروري رسمي"
        left_txt = "شعبة الحوادث المرورية"
    return f"""
    <div class="official-page-footer" dir="rtl">
        <div class="official-footer-line-primary"></div>
        <div class="official-footer-line-secondary"></div>
        <div class="official-footer-meta">
            <span class="footer-col-right">{right_txt}</span>
            <span class="footer-col-center">❖ {center_txt} — صفحة <span class="a4-page-current">1</span> من <span class="a4-page-total">1</span> ❖</span>
            <span class="footer-col-left">{left_txt}</span>
        </div>
    </div>
    """

def generate_clean_print_html(how_text, results_text, show_numbers=False):
    results_text = _strip_results_lead_in(results_text)
    page_counter_css = """
        @bottom-center {
            content: "صفحة " counter(page) " من " counter(pages);
            font-family: 'Tajawal', sans-serif;
            font-size: 10pt;
            color: #444;
        }
    """ if show_numbers else """
        @bottom-center { content: none !important; }
    """
    return f"""
    <!DOCTYPE html>
    <html lang="ar" dir="rtl">
    <head>
        <meta charset="UTF-8">
        <title>تقرير حادث مروري رسمي</title>
        <style>
            @import url('https://fonts.googleapis.com/css2?family=Tajawal:wght@400;700&display=swap');
            
            @page {{
                size: A4 portrait;
                margin: 0mm !important;
                {page_counter_css}
            }}
            body {{
                font-family: 'Tajawal', sans-serif;
                margin: 0;
                padding: 0;
                color: #000;
                background: #fff;
                direction: rtl;
                font-size: 11px;
                line-height: 1.6;
            }}
            .report-container {{
                width: 100%;
                max-width: 190mm;
                margin: 0 auto;
            }}
            .report-box {{
                border: 1.5px solid #111;
                border-radius: 6px;
                padding: 12px 15px;
                margin-bottom: 12px;
                page-break-inside: avoid; break-inside: avoid; page-break-after: avoid;
                break-inside: avoid;
                background-color: #fff;
            }}
            .section-title {{
                font-weight: 700;
                font-size: 13pt;
                background-color: #f1f5f9 !important;
                -webkit-print-color-adjust: exact;
                print-color-adjust: exact;
                padding: 6px 10px;
                border-bottom: 1.5px solid #111;
                margin: -12px -15px 10px -15px;
                border-radius: 4px 4px 0 0;
            }}
            .content-text {{
                white-space: pre-wrap;
                text-align: justify;
            }}
            /* ضبط الصور والقرائن المرئية لتتلاءم مع الصفحة ولا تسبب صفحات فارغة */
            .evidence-image-container {{
                display: flex;
                flex-wrap: wrap;
                gap: 10px;
                justify-content: center;
                margin-top: 10px;
                page-break-inside: avoid; break-inside: avoid; page-break-after: avoid;
                break-inside: avoid;
            }}
            .evidence-image-container img {{
                max-width: 45%;
                max-height: 60mm;
                object-fit: contain;
                border: 1px solid #ccc;
                border-radius: 4px;
                padding: 3px;
            }}
            .content-text, .report-box {{
                font-size: 11px;
            }}
            @media screen {{
                body {{
                    padding: 20px;
                    background: #e9ecef;
                }}
                .report-container {{
                    background: #fff;
                    padding: 15mm;
                    box-shadow: 0 4px 15px rgba(0,0,0,0.15);
                }}
            }}
            @media print {{
                body, .content-text, .report-box {{
                    font-size: 9px !important;
                }}
            }}
        
</style>
    </head>
    <body>
        <div class="report-container">
            <div class="report-box">
                <div class="section-title">أولاً: كيفية وقوع الحادث (الصياغة الفنية الدقيقة)</div>
                <div class="content-text">{how_text or "لم يتم إدخال نص."}</div>
            </div>
            <div class="report-box">
                <div class="section-title">ثانياً: نتائج الحادث والمسؤولية</div>
                <div class="content-text">{results_text or "لم يتم إدخال نص."}</div>
            </div>
        </div>
        <script>
            window.onload = function() {{
                setTimeout(function() {{ window.print(); }}, 400);
            }};
        </script>
    </body>
    </html>
    """

if st.session_state.active_tab == MAIN_TAB_OPTIONS[3]:
    st.subheader("📸 إرفاق صور موقع الحادث والمركبات للتقرير الرسمي")
    _max_accident_photos = MAX_ACCIDENT_PHOTOS
    if "gallery_photos" not in st.session_state:
        st.session_state.gallery_photos = list(st.session_state.get("accident_photos_data") or [])
    # قصّ القائمة عند الاسترجاع إن تجاوزت الحد الجديد
    if isinstance(st.session_state.gallery_photos, list) and len(st.session_state.gallery_photos) > _max_accident_photos:
        st.session_state.gallery_photos = st.session_state.gallery_photos[:_max_accident_photos]
    if "uploaded_ids" not in st.session_state:
        st.session_state.uploaded_ids = set(st.session_state.get("processed_file_keys") or set())
        for entry in st.session_state.gallery_photos:
            if entry.get("id"):
                st.session_state.uploaded_ids.add(entry["id"])
    if "deleted_photo_ids" not in st.session_state:
        st.session_state.deleted_photo_ids = set(st.session_state.get("deleted_photo_fingerprints") or set())
    else:
        st.session_state.deleted_photo_ids = set(st.session_state.deleted_photo_ids or set())
    # لا تعيّن session_state["mobile_gallery_uploader"] أبداً — أفرغ الرفع بمفتاح ديناميكي
    if "uploader_reset_id" not in st.session_state:
        st.session_state.uploader_reset_id = 0
    try:
        st.session_state.uploader_reset_id = int(st.session_state.uploader_reset_id or 0)
    except (TypeError, ValueError):
        st.session_state.uploader_reset_id = 0
    _gallery_uploader_key = f"mobile_gallery_uploader_{int(st.session_state.uploader_reset_id)}"
    # تنظيف المفتاح الثابت القديم ومفاتيح الرفع القديمة قبل إنشاء الودجت
    st.session_state.pop("mobile_gallery_uploader", None)
    for _stale_key in list(st.session_state.keys()):
        _sk = str(_stale_key)
        if _sk.startswith("mobile_gallery_uploader_") and _sk != _gallery_uploader_key:
            st.session_state.pop(_stale_key, None)
    gallery_uploads = st.file_uploader(
        "📸 اضغط هنا لاختيار صور الحادث من معرض الجوال (حتى 50 صورة)",
        type=None,
        accept_multiple_files=True,
        key=_gallery_uploader_key,
    )
    st.components.v1.html(
        """
<script>
(function () {
  var MAX = 50;
  var EDGE = 1400;
  var QUALITY = 0.78;
  var doc;
  try { doc = window.parent.document; } catch (err) { return; }
  if (!doc || !doc.body) return;
  function compress(file) {
    return new Promise(function (resolve) {
      if (!file || !file.type || file.type.indexOf("image/") !== 0) {
        resolve(null);
        return;
      }
      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () {
        var scale = Math.min(1, EDGE / Math.max(img.width || 1, img.height || 1));
        var canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(img.width * scale));
        canvas.height = Math.max(1, Math.round(img.height * scale));
        canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
        canvas.toBlob(function (blob) {
          URL.revokeObjectURL(url);
          if (!blob) { resolve(file); return; }
          var base = (file.name || "photo").split(".").slice(0, -1).join(".") || "photo";
          resolve(new File([blob], base + ".jpg", {type: "image/jpeg", lastModified: Date.now()}));
        }, "image/jpeg", QUALITY);
      };
      img.onerror = function () {
        URL.revokeObjectURL(url);
        resolve(file);
      };
      img.src = url;
    });
  }
  function bind(input) {
    input.setAttribute("accept", "image/*");
    if (input.dataset.bayyinahGallery === "1") return;
    input.dataset.bayyinahGallery = "1";
    input.addEventListener("change", function (event) {
      if (input.dataset.bayyinahPass === "send") {
        input.dataset.bayyinahPass = "";
        return;
      }
      var files = Array.prototype.slice.call(input.files || []);
      if (!files.length) return;
      event.stopImmediatePropagation();
      event.preventDefault();
      Promise.all(files.slice(0, MAX).map(compress)).then(function (out) {
        var transfer = new DataTransfer();
        out.forEach(function (file) { if (file) transfer.items.add(file); });
        input.dataset.bayyinahPass = "send";
        input.files = transfer.files;
        input.dispatchEvent(new Event("change", {bubbles: true}));
      });
    }, true);
  }
  function scan() {
    var root = doc.querySelector('[class*="st-key-mobile_gallery_uploader"]') || doc;
    root.querySelectorAll('input[type="file"]').forEach(bind);
  }
  if (!doc.body.dataset.bayyinahGalleryObserver) {
    doc.body.dataset.bayyinahGalleryObserver = "1";
    new MutationObserver(scan).observe(doc.body, {childList: true, subtree: true});
  }
  scan();
})();
</script>
        """,
        height=0,
    )
    gallery_photos = list(st.session_state.gallery_photos or [])
    uploaded_ids = set(st.session_state.uploaded_ids or set())
    deleted_ids = set(st.session_state.deleted_photo_ids or set())
    # أزل فوراً أي صورة محذوفة أعادها الـ file_uploader أو الاسترجاع
    gallery_photos = [e for e in gallery_photos if isinstance(e, dict) and e.get("id") not in deleted_ids]
    photo_limit_hit = False
    absorbed_uploads = False
    if gallery_uploads:
        for item in gallery_uploads:
            uid = f"{getattr(item, 'name', '')}_{getattr(item, 'size', 0)}"
            if uid in deleted_ids:
                # صورة حُذفت سابقاً — لا تُعاد من الودجت
                uploaded_ids.add(uid)
                continue
            if uid in uploaded_ids:
                continue
            if len(gallery_photos) >= _max_accident_photos:
                photo_limit_hit = True
                continue
            image_b64 = convert_gallery_image(item, cache_key=uid)
            if not image_b64:
                continue
            gallery_photos.append({
                "id": uid,
                "b64": image_b64,
                "caption": "",
            })
            uploaded_ids.add(uid)
            absorbed_uploads = True
        # حتى التكرارات: أفرغ ودجت الرفع بمفتاح ديناميكي بدل تعيين session_state
        absorbed_uploads = True
    st.session_state.gallery_photos = gallery_photos
    st.session_state.uploaded_ids = uploaded_ids
    st.session_state.deleted_photo_ids = deleted_ids
    st.session_state["deleted_photo_fingerprints"] = set(deleted_ids)
    if photo_limit_hit:
        st.warning("تم الوصول للحد الأقصى (50 صورة).")
    # مزامنة قائمة الحفظ/الاسترجاع بنفس الحد
    st.session_state["accident_photos_data"] = list(gallery_photos[:_max_accident_photos])
    if absorbed_uploads:
        st.session_state.uploader_reset_id = int(st.session_state.get("uploader_reset_id") or 0) + 1
        st.rerun()
    pending_remove = None
    for row_start in range(0, len(gallery_photos), 2):
        cols = st.columns(2)
        for offset, entry in enumerate(gallery_photos[row_start:row_start + 2]):
            number = row_start + offset + 1
            cap_key = f"annex_cap_{entry['id']}"
            if cap_key not in st.session_state:
                st.session_state[cap_key] = entry.get("caption") or ""
            with cols[offset]:
                preview_b64 = entry["b64"].split(",", 1)[-1]
                photo_alt = str(entry.get("caption") or "").strip() or f"صورة موقع الحادث رقم {number}"
                st.image(base64.b64decode(preview_b64), width=320, alt=photo_alt)
                if st.button("🗑️ حذف هذه الصورة", key=f"del_photo_{entry['id']}"):
                    pending_remove = entry["id"]
                entry["caption"] = st.text_input("تعليق الصورة", key=cap_key)
    if pending_remove:
        deleted_ids = set(st.session_state.get("deleted_photo_ids") or set())
        deleted_ids.add(pending_remove)
        st.session_state.deleted_photo_ids = deleted_ids
        st.session_state["deleted_photo_fingerprints"] = set(deleted_ids)
        # أبقِ المعرف في uploaded_ids حتى لا يُعاد امتصاصه من file_uploader قبل إعادة ضبط المفتاح
        _uids = set(st.session_state.get("uploaded_ids") or set())
        _uids.add(pending_remove)
        st.session_state.uploaded_ids = _uids
        st.session_state.gallery_photos = [
            entry for entry in gallery_photos if entry.get("id") != pending_remove
        ]
        st.session_state["accident_photos_data"] = list(st.session_state.gallery_photos[:_max_accident_photos])
        # حدّث عداد مفتاح الرفع لإفراغ ودجت file_uploader فوراً
        st.session_state.uploader_reset_id = int(st.session_state.get("uploader_reset_id") or 0) + 1
        st.rerun()
    
def build_full_a4_report_html():
    """يبني HTML التقرير الكامل A4. يُستدعى فقط عند التبويب الرابع أو عند ضغط الطباعة."""
    _load_remembered_sketch()
    _load_remembered_aerial()
    sketch_src = str(st.session_state.get("sketch_data_url") or "").strip()
    if not sketch_src.startswith("data:image/") and SKETCH_URI_PATH.is_file():
        try:
            stored_uri = SKETCH_URI_PATH.read_text(encoding="utf-8").strip()
        except OSError:
            stored_uri = ""
        if stored_uri.startswith("data:image/"):
            sketch_src = stored_uri
    if not sketch_src.startswith("data:image/"):
        adopted_path = SAVED_IMAGES_DIR / "adopted_sketch.png"
        if adopted_path.is_file():
            try:
                sketch_src = "data:image/png;base64," + base64.b64encode(adopted_path.read_bytes()).decode("ascii")
            except OSError:
                sketch_src = ""
    aerial_src = str(st.session_state.get("aerial_sketch_data_url") or st.session_state.get("aerial_data_url") or "").strip()
    media_mode = _sync_report_media_mode_from_flags()
    show_sketch_media = media_mode in ("كلاهما", "كروكي فقط") and bool(st.session_state.get("include_sketch", True))
    show_aerial_media = media_mode in ("كلاهما", "جوي فقط") and bool(st.session_state.get("include_aerial", True))
    if not show_sketch_media:
        sketch_src = ""
    if not show_aerial_media:
        aerial_src = ""
    safe_sketch_src = html.escape(sketch_src, quote=True) if sketch_src.startswith("data:image/") else ""
    safe_aerial_src = html.escape(aerial_src, quote=True) if aerial_src.startswith("data:image/") else ""
    
    def _framed_shot(title, src, alt, max_height, compact=False):
        title_style = (
            "font-weight:800; font-size:10.5px; text-align:center; padding:2px 6px; margin-bottom:2px;"
            if compact else
            "font-weight:800; font-size:12.5px; text-align:center; margin-bottom:1.2mm;"
        )
        frame_pad = "3px" if compact else "1.6mm"
        return (
            f'<div style="border:1.4px solid #000; background:#fff; padding:{frame_pad}; box-sizing:border-box;">'
            f'<div style="{title_style}">{title}</div>'
            f'<img src="{src}" alt="{alt}" style="width:100%; max-height:{max_height}; height:auto; object-fit:contain; display:block; margin:0 auto;">'
            "</div>"
        )
    
    _single_img = "width:100%; max-height:84mm; height:auto; object-fit:contain; display:block; margin:0 auto;"
    if safe_sketch_src and safe_aerial_src and st.session_state.get("aerial_place") == "beside":
        sketch_figure = (
            '<div style="display:flex; justify-content:space-between; width:100%; align-items:stretch; gap:3mm;">'
            f'<div style="width:49%;">{_framed_shot("الكروكي التوضيحي", safe_sketch_src, "كروكي الحادث", "84mm", True)}</div>'
            f'<div style="width:49%;">{_framed_shot("التصوير الجوي الفضائي", safe_aerial_src, "لقطة التصوير الجوي", "84mm", True)}</div>'
            "</div>"
        )
    elif safe_sketch_src and safe_aerial_src:
        sketch_figure = (
            _framed_shot("الكروكي التوضيحي", safe_sketch_src, "كروكي الحادث", "84mm", True)
            + '<div style="height:2mm;"></div>'
            + _framed_shot("التصوير الجوي الفضائي", safe_aerial_src, "لقطة التصوير الجوي", "84mm", True)
        )
    elif safe_aerial_src:
        sketch_figure = (
            f'<img src="{safe_aerial_src}" alt="لقطة التصوير الجوي" style="{_single_img}">'
        )
    elif safe_sketch_src:
        sketch_figure = (
            f'<img src="{safe_sketch_src}" alt="كروكي الحادث" style="{_single_img}">'
        )
    else:
        sketch_figure = '<div style="width:100%;height:84mm;border:1.5px solid #000;border-radius:4px;background:#fff;"></div>'
    logo_src = get_base64_image("traffic_logo.png")
    sig_officer = _signature_data_url("signature.png", "signature.jpg", "signature.jpeg")
    stored_sig = str(st.session_state.get("sig_base64") or "").strip()
    if not sig_officer and stored_sig.startswith("data:image/"):
        sig_officer = stored_sig
    elif not sig_officer and stored_sig:
        sig_officer = get_base64_image(stored_sig)
    sig_supervisor = _signature_data_url(
        "signature_supervisor.png",
        "signature_supervisor.jpg",
        "signature_supervisor.jpeg",
    )
    sig_manager = _signature_data_url(
        "signature_manager.png",
        "signature_manager.jpg",
        "signature_manager.jpeg",
    )
    # تهيئة محلية صريحة من session_state — يمنع UnboundLocalError بعد فصل الدالة عن نطاق السايدبار
    _dept_defaults = default_dept_staff_for()
    dept_region = _page1_cell(
        st.session_state.get("p1_dept_region")
        or _dept_defaults.get("dept_region")
        or ""
    )
    dept_branch = _page1_cell(
        st.session_state.get("p1_dept_branch")
        or _dept_defaults.get("dept_section")
        or ""
    )
    officer_1_name = _page1_cell(st.session_state.get("officer_1_name") or "")
    officer_1_rank = _page1_cell(st.session_state.get("officer_1_rank") or "")
    officer_2_name = _page1_cell(st.session_state.get("officer_2_name") or "")
    officer_2_rank = _page1_cell(st.session_state.get("officer_2_rank") or "")
    manager_name = _page1_cell(st.session_state.get("manager_name") or "")
    manager_rank = _page1_cell(st.session_state.get("manager_rank") or "")
    def build_header():
        logo_html = f'<img src="{logo_src}" alt="شعار المرور">' if logo_src else '<div class="logo-fallback">الأمن العام<br>المرور</div>'
        return f"""
        <div class="header-Title">بسم الله الرحمن الرحيم</div>
        <div class="header-box">
            <div class="header-right">
                المملكة العربية السعودية<br>وزارة الداخلية<br>الأمن العام<br>الإدارة العامة للمرور<br>{dept_region}<br>{dept_branch}
            </div>
            <div class="header-logo">{logo_html}</div>
            <div class="header-center">
                الرقم: ...........................<br>
                التاريخ: ..........................<br>
                المشفوعات: ....................<br>
                الموضوع: .......................
            </div>
        </div>
        """
    # قراءة كل حقول A4 من session_state فقط — لا تعتمد على متغيرات محلية عبر التبويبات
    _a4 = load_a4_report_fields_from_session()
    _party_columns = list(_PARTY_TABLE_COLUMNS)
    _vehicle_columns = list(_VEHICLE_TABLE_COLUMNS)
    parties_df = _a4["parties_df"]
    vehicles_df = _a4["vehicles_df"]
    acc_num = _a4["acc_num"]
    acc_date = _a4["acc_date"]
    acc_time = _a4["acc_time"]
    acc_loc = _a4["acc_loc"]
    acc_type = _a4["acc_type"]
    acc_injuries = _a4["acc_injuries"]
    acc_deaths = _a4["acc_deaths"]
    acc_weather = _a4["acc_weather"]
    acc_cause = _a4["acc_cause"]
    acc_results = _a4["acc_results"]
    acc_how = _a4["acc_how"]
    accident_nature = str(_a4["accident_nature"] or "")
    accident_nature_val = str(_a4["accident_nature_val"] or accident_nature)
    rights_status = str(_a4["rights_status"] or "")
    rights_status_val = str(_a4["rights_status_val"] or rights_status)
    participating_agency = _a4["participating_agency"]
    escaped_vehicles = _a4["escaped_vehicles"]
    shots_fired = _a4["shots_fired"]
    contraband_found = _a4["contraband_found"]
    road_name_sign = _a4["road_name_sign"]
    legend_keys = _a4["legend_keys"]
    final_actions_html = _a4["final_actions_html"]
    liability_html = _a4["liability_html"]
    
    parties_head = "".join(f"<th>{label}</th>" for _key, label in _party_columns)
    vehicles_head = "".join(f"<th>{label}</th>" for _key, label in _vehicle_columns)
    if not isinstance(parties_df, pd.DataFrame):
        parties_df = pd.DataFrame(st.session_state.get("parties") or [])
    if not isinstance(vehicles_df, pd.DataFrame):
        vehicles_df = pd.DataFrame(st.session_state.get("vehicles") or [])
    # تنظيف None/NaN قبل الطباعة + مزامنة صفات الأطراف بأسماء السائقين
    if not parties_df.empty:
        _a4_parties, _ = _normalize_party_qualification_rows(_frame_records(parties_df))
        _a4_parties = _normalize_party_identity_rows(_a4_parties)
        parties_df = pd.DataFrame(_a4_parties)
    _a4_party_records = (
        _frame_records(parties_df) if isinstance(parties_df, pd.DataFrame) and not parties_df.empty
        else list(st.session_state.get("parties") or [])
    )
    _a4_vehicles_records = _normalize_vehicle_serial_rows(
        _filter_report_vehicle_records(
            _a4_party_records,
            (
                _frame_records(vehicles_df) if isinstance(vehicles_df, pd.DataFrame) and not vehicles_df.empty
                else list(st.session_state.get("vehicles") or [])
            ),
        )
    )
    vehicles_df = pd.DataFrame(_a4_vehicles_records)
    # بعد رسم حقول الأطراف: احسب المسميات فقط دون كتابة مفاتيح الودجات
    refresh_party_role_titles(
        parties=_a4_party_records,
        vehicles=_a4_vehicles_records,
        force=False,
        update_widget_state=False,
    )
    parties_rows = ""
    for _, row in parties_df.iterrows():
        cells = []
        role_val = _page1_cell(row.get("المشاركة", ""))
        printed_role = role_val
        if _is_companion_role(role_val):
            _veh_no = _vehicle_ordinal_for_party_row(row.to_dict(), _a4_party_records)
            _ord = _VEHICLE_ORDINALS_AR.get(int(_veh_no) or 1, "الأولى")
            _kind = "راكب" if "راكب" in role_val and "مرافق" not in role_val else "مرافق"
            printed_role = f"{_kind} (المركبة {_ord})"
        elif "مشاة" in role_val or "عابر" in role_val:
            printed_role = "مشاة"
        for key, _label in _party_columns:
            if key == "التأهيل":
                cells.append(f"<td style=\"text-align:center; vertical-align:middle;\">{_party_qualification_cell_html(role_val, row.get(key, ''))}</td>")
            elif key == "المشاركة":
                cells.append(f"<td>{html.escape(printed_role)}</td>")
            elif key == PARTY_ID_COLUMN:
                cells.append(f"<td>{html.escape(_first_alias_text(row.to_dict(), _PARTY_ID_ALIASES))}</td>")
            else:
                cells.append(f"<td>{html.escape(_page1_cell(row.get(key, '')))}</td>")
        parties_rows += "<tr>" + "".join(cells) + "</tr>"
    _expired_summary_bits = []
    for _ep in _party_rows_for_liability(_a4_party_records):
        if not _is_expired_license_driver(_ep):
            continue
        _expired_summary_bits.append(
            f"{_ep.get('الطرف') or 'سائق'} / {_ep.get('الاسم') or 'بدون اسم'} — رخصة منتهية"
        )
    drivers_license_summary_html = ""
    if _expired_summary_bits:
        drivers_license_summary_html = (
            "<p style='margin:8px 0 0; font-size:13px; font-weight:700; color:#9a3412;'>"
            "ملخص السائقين: "
            + html.escape(" · ".join(_expired_summary_bits))
            + "</p>"
        )
    vehicles_rows = ""
    for row in _a4_vehicles_records:
        if not isinstance(row, dict):
            continue
        vehicles_rows += "<tr>" + "".join(
            (
                f"<td>{html.escape(_first_alias_text(row, _VEHICLE_SERIAL_ALIASES))}</td>"
                if key == VEHICLE_SERIAL_COLUMN
                else f"<td>{html.escape(_page1_cell(row.get(key, '')))}</td>"
            )
            for key, _label in _vehicle_columns
        ) + "</tr>"
    _p1_party_count = int(parties_df.shape[0]) if isinstance(parties_df, pd.DataFrame) else 0
    _p1_vehicle_count = len([r for r in (_a4_vehicles_records or []) if isinstance(r, dict)])
    # الحوادث الاستثنائية الضخمة فقط: فصل جدول المركبات لورقة A4 مستقلة بترويسة وتذييل
    _split_vehicles_page = bool(vehicles_rows.strip()) and (_p1_party_count > 5 or _p1_vehicle_count > 4)
    _p1_onpage_vehicle_count = 0 if _split_vehicles_page else int(_p1_vehicle_count or 0)
    _p1_total_rows = int(_p1_party_count or 0) + _p1_onpage_vehicle_count
    if _p1_total_rows >= 10:
        _p1_density = "p1-expand-tight"
    elif _p1_total_rows >= 7:
        _p1_density = "p1-expand-mid"
    else:
        _p1_density = "p1-expand-comfort"
    p1_page_class = f"a4-sheet page report-page page-flow page-p1 {_p1_density}"
    acc_num = _page1_cell(acc_num)
    acc_date = _page1_cell(acc_date)
    acc_time = _page1_cell(acc_time)
    acc_loc = _page1_cell(acc_loc)
    acc_type = _page1_cell(acc_type)
    acc_injuries = _page1_cell(acc_injuries)
    acc_deaths = _page1_cell(acc_deaths)
    acc_weather = _page1_cell(acc_weather)
    acc_cause = _page1_cell(acc_cause)
    acc_results = _page1_cell(acc_results)
    acc_how = _page1_cell(acc_how)
    # dept_region/dept_branch/officer_*/manager_* مُهيَّأة أعلاه من session_state قبل build_header
    # جدول معد التقرير: الأعمدة المفعّلة فقط، وبالترتيب مباشر ثم مشرف ثم مدير
    _staff_titles = load_permanent_dept_staff() or {}
    _mubasher_title = _clean_report_title(
        st.session_state.get("officer_report_title")
        or _staff_titles.get("officer_report_title")
        or "مباشر الحوادث",
        "مباشر الحوادث",
    )
    _supervisor_title = _clean_report_title(
        st.session_state.get("supervisor_report_title")
        or _staff_titles.get("supervisor_report_title")
        or "مشرف الحوادث",
        "مشرف الحوادث",
    )
    _mgr_title = _clean_manager_report_title(
        st.session_state.get("manager_report_title")
        or _staff_titles.get("manager_report_title"),
        st.session_state.get("manager_title")
        or _staff_titles.get("manager_title"),
    )
    active_signers = []
    if _signer_visible("show_mubasher"):
        active_signers.append({
            "title": _mubasher_title,
            "name": officer_1_name,
            "rank": officer_1_rank,
            "sig": _signature_box(sig_officer),
        })
    if _signer_visible("show_mushrif"):
        active_signers.append({
            "title": _supervisor_title,
            "name": officer_2_name,
            "rank": officer_2_rank,
            "sig": _signature_box(sig_supervisor),
        })
    if _signer_visible("show_mudir"):
        active_signers.append({
            "title": _mgr_title,
            "name": manager_name,
            "rank": manager_rank,
            "sig": _signature_box(sig_manager),
        })
    sign_block_html = ""
    if len(active_signers) > 0:
        sign_col_count = len(active_signers)
        sign_col_width = 100 / sign_col_count
        sign_width_css = f"{sign_col_width:.4f}".rstrip("0").rstrip(".")
        sign_colgroup = "".join(
            f'<col style="width:{sign_width_css}% !important">' for _ in active_signers
        )
        sign_header_cells = "".join(
            f'<th style="width:{sign_width_css}% !important">{html.escape(str(signer.get("title") or ""))}</th>'
            for signer in active_signers
        )
        sign_name_cells = "".join(
            f'<td style="width:{sign_width_css}% !important">الاسم: {html.escape(str(signer.get("name") or ""))}</td>'
            for signer in active_signers
        )
        sign_rank_cells = "".join(
            f'<td style="width:{sign_width_css}% !important">الرتبة: {html.escape(str(signer.get("rank") or ""))}</td>'
            for signer in active_signers
        )
        sign_sig_cells = "".join(
            f'<td style="width:{sign_width_css}% !important">{signer.get("sig") or ""}</td>'
            for signer in active_signers
        )
        sign_block_html = f"""
                <div class="a4-keep-together sign-block">
                <table class="sign-table" role="table">
                    <colgroup>{sign_colgroup}</colgroup>
                    <thead>
                    <tr><th colspan="{sign_col_count}">معد التقرير</th></tr>
                    <tr>{sign_header_cells}</tr>
                    </thead>
                    <tbody>
                    <tr>{sign_name_cells}</tr>
                    <tr>{sign_rank_cells}</tr>
                    <tr class="sig-row">{sign_sig_cells}</tr>
                    </tbody>
                </table>
                </div>
        """
    accident_nature_val = _page1_cell(accident_nature_val)
    rights_status_val = _page1_cell(rights_status_val)
    participating_agency = _page1_cell(participating_agency)
    escaped_vehicles = _page1_cell(escaped_vehicles)
    shots_fired = _page1_cell(shots_fired)
    contraband_found = _page1_cell(contraband_found)
    road_name_sign = _page1_cell(road_name_sign)
    acc_results = _strip_results_lead_in(acc_results)
    results_html = "<br>".join(html.escape(line) for line in str(acc_results or "").split("\n") if line.strip())
    acc_how_html = html.escape(str(acc_how or "")).replace("\n", "<br>")
    a4_autofit_base_font_px = _estimate_a4_autofit_base_font_px(
        results_text=str(acc_results or ""),
        how_text=str(acc_how or ""),
        liability_html=str(liability_html or ""),
        actions_html=str(final_actions_html or ""),
        rights_text=str(rights_status_val or ""),
    )
    criminal_details_html = ""
    accident_nature = str(
        st.session_state.get("accident_nature")
        or accident_nature_val
        or accident_nature
        or ""
    )
    if "جنائي" in accident_nature:
        criminal_details_html = f"""
            <div class="table-scroll"><table>
                <tr><th>تفاصيل الشق الجنائي والأمني</th></tr>
                <tr><td style="text-align:right;">الجهة الأمنية المباشرة: {html.escape(str(participating_agency or ""))}</td></tr>
                <tr><td style="text-align:right;">بيانات المركبات الهاربة أو المعترضة: {html.escape(str(escaped_vehicles or ""))}</td></tr>
                <tr><td style="text-align:right;">هل تم إطلاق نار أثناء المطاردة؟ {html.escape(str(shots_fired or ""))}</td></tr>
                <tr><td style="text-align:right;">نتيجة تفتيش المركبة: {html.escape(str(contraband_found or ""))}</td></tr>
            </table></div>
        """
    official_footer_html = build_official_page_footer_html(
        st.session_state.get("p1_dept_region", dept_region),
        st.session_state.get("p1_dept_branch", dept_branch),
    )
    # الصفحة 2: النتائج + الكيفية + الرأي كاملاً في ورقة واحدة — بلا شطر لصفحات إضافية
    # صفحات ديناميكية بالكامل: 6 صور/صفحة حتى MAX_ACCIDENT_PHOTOS مع ترقيم متسلسل 1…N
    photos_list = list(st.session_state.get("gallery_photos") or [])[:MAX_ACCIDENT_PHOTOS]
    # إذا اختار المستخدم حذف صفحة الكروكي (حادث قديم) تخطَّ الصفحة نهائياً حتى مع وجود كروكي/جوي
    _omit_sketch_page = st.session_state.get("include_sketch", True) is not True
    include_sketch = (not _omit_sketch_page) and bool(safe_sketch_src or safe_aerial_src)
    photos_pages_html = ""
    photos_per_page = 6
    annex_first_page = 5 if include_sketch else 4
    for page_idx in range(0, len(photos_list), photos_per_page):
        page_photos = photos_list[page_idx:page_idx + photos_per_page]
        if not page_photos:
            continue
        photo_cards = ""
        for offset, entry in enumerate(page_photos):
            number = page_idx + offset + 1
            safe_caption = html.escape(entry.get("caption") or "")
            photo_cards += f"""
        <div class="photo-card">
            <img src="{entry['b64']}" alt="صورة {number}">
            <div class="photo-meta">{number}<br>{safe_caption}</div>
        </div>
        """
        page_number = annex_first_page + (page_idx // photos_per_page)
        photos_pages_html += f"""
        <div class="a4-sheet page report-page photo-annex">
            {build_header()}
            <div class="a4-sheet-body a4-keep-together" style="flex:1 1 auto; min-height:0; overflow:hidden;">
            <div class="section-badge">ملحق الصور الفوتوغرافية لموقع الحادث</div>
            <div class="photo-grid">{photo_cards}</div>
            </div>
            {official_footer_html}
        </div>
        """
    page_number_css = ""
    body_class = ""
    sketch_page_html = ""
    legend_cells = []
    for legend_index, legend_line in enumerate(legend_keys, start=1):
        legend_text = html.escape(str(legend_line or "").strip())
        if not legend_text:
            continue
        legend_cells.append(
            f"<td style=\"font-size:10px; padding:3px 6px; text-align:right; line-height:1.2;\">({legend_index}) {legend_text}</td>"
        )
    legend_rows = ""
    for pair_start in range(0, len(legend_cells), 2):
        pair = legend_cells[pair_start:pair_start + 2]
        if len(pair) == 1:
            pair.append("<td></td>")
        legend_rows += "<tr>" + "".join(pair) + "</tr>"
    legend_table_html = (
        '<table class="sketch-legend" style="width:100%; border-collapse:collapse; margin:2mm 0 0 0; max-height:15mm; overflow:hidden;">'
        f"{legend_rows}</table>"
        if legend_rows else ""
    )
    if include_sketch:
        sketch_page_html = f"""
        <div class="a4-sheet page report-page">
            {build_header()}
            <div class="a4-sheet-body a4-keep-together" style="flex:1 1 auto; min-height:0; display:flex; flex-direction:column; overflow:hidden;">
            <div class="section-badge">كروكي وتوثيق موقع الحادث</div>
            <div style="width:100%; text-align:center; margin-top:2px; flex:1 1 auto;">
                {sketch_figure}
            </div>
            {legend_table_html}
            </div>
            {official_footer_html}
        </div>
        """
    full_report_html = f"""
    <!DOCTYPE html>
    <html lang="ar" dir="rtl">
    <head>
    <meta charset="UTF-8">
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Tajawal:wght@500;700&display=swap');
        @page {{ size: A4 portrait; margin: 0mm !important; }}
        *, *::before, *::after {{ box-sizing: border-box; }}
        html, body {{
            height: auto !important; max-height: none !important; margin: 0;
            display: block !important; overflow: visible !important;
        }}
        body {{
            font-family: 'Tajawal', sans-serif; background: #e5e7eb; margin: 0;
        }}
        .report-viewport,
        .report-sheet,
        .report-wrapper,
        .print-container,
        .pages-wrapper,
        .preview-container {{
            display: block !important;
            height: auto !important;
            max-height: none !important;
            overflow: visible !important;
            box-sizing: border-box;
        }}
        .report-viewport {{
            width: 100%; max-width: none;
            -webkit-overflow-scrolling: touch;
        }}
        .report-sheet {{
            width: 210mm; min-width: 210mm; max-width: 210mm; margin: 0 auto;
            transform: none;
        }}
        :root {{
            --shared-box-font: {a4_autofit_base_font_px}px;
            --shared-line-height: 1.5;
            --shared-box-pad: 10px;
            --section-gap: 6px;
            --a4-box-pad: 10px;
            --a4-box-margin: 6px;
            --a4-badge-margin: 3mm;
            --a4-badge-pad-y: 3px;
            --a4-sheet-w: 210mm;
            --a4-sheet-h: 295mm;
            --a4-pad-y: 7mm;
            --a4-pad-x: 11mm;
        }}
        .report-sheet .header-Title,
        .report-sheet .section-badge {{
            font-size: 13px !important; font-weight: 700;
        }}
        .report-sheet .box-content:not(.autofit-box):not(.section-box):not(.content-box):not(.report-box),
        .report-sheet .header-box,
        .report-sheet .photo-meta {{
            font-size: 11.5px !important; font-weight: 600;
        }}
        .report-sheet th,
        .report-sheet td {{
            font-size: 11.5px !important; font-weight: 600;
        }}
        .report-sheet th {{ font-weight: 700; }}
        /* حاوية ورقة A4 الموحدة — 295mm لتفادي صفحة Chrome البيضاء بعد تجاوز 296.9mm */
        .a4-sheet, .page, .report-page, .a4-page {{
            --shared-box-font: {a4_autofit_base_font_px}px;
            --shared-line-height: 1.5;
            --shared-box-pad: 10px;
            --section-gap: 6px;
            background: white;
            width: 210mm; min-width: 210mm; max-width: 210mm;
            height: 295mm !important; min-height: 295mm !important; max-height: 295mm !important;
            margin: 0 auto 12mm auto;
            padding: 7mm 11mm 6mm 11mm !important;
            box-sizing: border-box !important; position: relative;
            display: flex; flex-direction: column; justify-content: space-between;
            overflow: hidden !important;
            box-shadow: 0 4px 12px rgba(0,0,0,0.15);
            page-break-after: always; break-after: page;
            page-break-inside: avoid; break-inside: avoid;
            transform: none; flex-shrink: 0;
        }}
        .a4-sheet:last-of-type, .page:last-of-type, .report-page:last-of-type, .a4-page:last-of-type {{
            page-break-after: auto; break-after: auto;
        }}
        .a4-sheet-body, .p1-body-flex, .page-body, .page-body-flex, .autofit-page-body, .p3-body-flex {{
            flex: 1 1 auto;
            min-height: 0;
            overflow: hidden;
        }}
        /* توحيد صناديق المحتوى (أسماء فهد + الأسماء الفعلية الحالية) */
        .page .section-box,
        .page .content-box,
        .page .report-box,
        .page .box-content.autofit-box,
        .page .liability-box.autofit-box,
        .a4-page .section-box,
        .a4-page .content-box,
        .a4-page .report-box,
        .a4-page .box-content.autofit-box,
        .a4-page .liability-box.autofit-box {{
            font-size: var(--shared-box-font, 13.5px) !important;
            line-height: var(--shared-line-height, 1.42) !important;
            padding: var(--shared-box-pad, 12px) !important;
            padding-bottom: 10px !important;
            margin-bottom: var(--section-gap, 8px) !important;
            box-sizing: border-box;
            height: auto !important;
            max-height: none !important;
            overflow: visible !important;
            flex-shrink: 0 !important;
        }}
        .page .section-box *:not(.statute-quote):not(.statute-line),
        .page .content-box *:not(.statute-quote):not(.statute-line),
        .page .report-box *:not(.statute-quote):not(.statute-line),
        .page .box-content.autofit-box *:not(.statute-quote):not(.statute-line),
        .a4-page .section-box *:not(.statute-quote):not(.statute-line),
        .a4-page .content-box *:not(.statute-quote):not(.statute-line),
        .a4-page .report-box *:not(.statute-quote):not(.statute-line),
        .a4-page .box-content.autofit-box *:not(.statute-quote):not(.statute-line) {{
            font-size: inherit !important;
            line-height: inherit !important;
        }}
        .page .statute-quote,
        .page .statute-line,
        .a4-page .statute-quote,
        .a4-page .statute-line,
        .page .statute-quote *,
        .page .statute-line *,
        .a4-page .statute-quote *,
        .a4-page .statute-line * {{
            font-size: calc(var(--shared-box-font, 13.5px) * 0.93) !important;
            line-height: var(--shared-line-height, 1.60) !important;
            color: #1d4e89 !important;
            font-weight: 600 !important;
        }}
        .page .statute-quote,
        .page .statute-line,
        .a4-page .statute-quote,
        .a4-page .statute-line {{
            margin: 4px 14px 6px 0;
            white-space: normal;
            overflow-wrap: anywhere;
        }}
        /* الصفحة 2 فقط: ضغط إضافي (~22mm) لتفادي الصفحة البيضاء وقص الترويسة */
        .a4-sheet.page-p2,
        .page.page-p2 {{
            overflow: hidden !important;
            height: 295mm !important;
            min-height: 295mm !important;
            max-height: 295mm !important;
            padding: 7mm 11mm 6mm 11mm !important;
        }}
        .page-p2 .header-box {{
            margin-bottom: 2mm !important;
            min-height: 64px !important;
        }}
        .page-p2 .header-Title {{
            margin-bottom: 1mm !important;
        }}
        .page-p2 .a4-sheet-body,
        .page-p2 .page-body,
        .page-p2 .page-body-flex,
        .page-p2 .autofit-page-body {{
            overflow: hidden !important;
            gap: 1px !important;
            justify-content: flex-start !important;
        }}
        .page-p2 .section-badge {{
            margin: 2px auto 1px auto !important;
            padding: 2px 12px !important;
            font-size: 11px !important;
        }}
        .page-p2 .a4-keep-together,
        .page-p2 .liability-section,
        .page-p2 .p2-section {{
            page-break-inside: auto !important;
            break-inside: auto !important;
            page-break-after: avoid !important;
            break-after: avoid !important;
        }}
        .page-p2 .box-content,
        .page-p2 .results-box,
        .page-p2 .how-happened-box,
        .page-p2 .liability-box,
        .page-p2 .box-content.liability-box,
        .page-p2 .section-box,
        .page-p2 .content-box,
        .page-p2 .report-box {{
            font-size: 9.4px !important;
            line-height: 1.28 !important;
            padding: 4px 8px !important;
            margin-bottom: 1px !important;
            overflow: hidden !important;
            max-height: none !important;
            height: auto !important;
        }}
        .page-p2 .liability-heading,
        .page-p2 .liability-reason,
        .page-p2 .liability-admin-note,
        .page-p2 .liability-owner-solidarity,
        .page-p2 .liability-block,
        .page-p2 .liability-preamble,
        .page-p2 .liability-nonresp,
        .page-p2 .liability-box > div,
        .page-p2 .liability-box p,
        .page-p2 .liability-box li {{
            font-size: 9.4px !important;
            line-height: 1.28 !important;
            margin: 1px 0 !important;
        }}
        .a4-sheet .liability-box,
        .page .liability-box,
        .a4-page .liability-box,
        .box-content.liability-box {{
            text-align: justify !important;
            direction: rtl !important;
            line-height: 1.36 !important;
            font-size: 10px !important;
            padding: 5px 9px !important;
            overflow: visible !important;
            max-height: none !important;
            height: auto !important;
        }}
        .a4-sheet .liability-reason,
        .page .liability-reason,
        .a4-page .liability-reason {{
            font-size: 10px !important;
            line-height: 1.36 !important;
            margin: 1px 0 !important;
        }}
        .page .liability-admin-note,
        .a4-page .liability-admin-note {{
            font-weight: 600 !important;
            margin: 1px 0 !important;
            text-align: justify !important;
        }}
        .page .liability-heading,
        .a4-page .liability-heading,
        .page .liability-nonresp,
        .a4-page .liability-nonresp {{
            font-weight: 700 !important;
            margin: 1px 0 !important;
            color: #0f3d2e !important;
            text-align: justify !important;
        }}
        .page .liability-heading strong,
        .a4-page .liability-heading strong {{
            font-weight: 700 !important;
            color: #0f3d2e !important;
        }}
        .page .liability-preamble,
        .a4-page .liability-preamble {{
            margin: 1px 0 2px 0 !important;
            font-weight: 600 !important;
            color: #1a1a1a !important;
        }}
        .page .liability-reasons,
        .a4-page .liability-reasons {{
            margin: 4px 0 8px 0;
            padding: 0;
            list-style-type: none;
        }}
        .page .liability-reason,
        .a4-page .liability-reason {{
            margin-bottom: 4px;
            padding-right: 10px;
            text-indent: 0;
            text-align: justify !important;
            line-height: 1.48 !important;
        }}
        .page .liability-block,
        .a4-page .liability-block {{
            margin-bottom: 8px;
        }}
        .page .liability-divider,
        .a4-page .liability-divider {{
            border: 0;
            border-top: 1px solid #d1fae5;
            margin: 7px 0;
        }}
        .page .liability-nonresp,
        .a4-page .liability-nonresp {{
            margin-top: 8px;
            padding-top: 6px;
            border-top: 1px solid #eee;
        }}
        .report-sheet table,
        .report-sheet .table-scroll,
        .report-sheet .box-content,
        .report-sheet .header-box,
        .report-sheet .photo-grid,
        .report-sheet p,
        .report-sheet li {{
            width: 100%; max-width: 100%; box-sizing: border-box;
        }}
        .page-flow {{
            display: flex; flex-direction: column; justify-content: space-between;
            box-sizing: border-box;
        }}
        .page-flow table:not(.sign-table) th,
        .page-flow table:not(.sign-table) td {{
            padding: 4px 7px;
        }}
        .page-flow table.sign-table th,
        .page-flow table.sign-table td {{
            display: table-cell !important;
            width: auto !important;
            padding: 8px 6px !important;
        }}
        .page-body,
        .page-body-flex,
        .autofit-page-body {{
            flex: 1 0 auto;
            min-height: 0;
            display: flex;
            flex-direction: column;
            justify-content: flex-start;
            gap: var(--section-gap, 8px);
            overflow: visible !important;
            height: auto !important;
            max-height: none !important;
            width: 100%;
            box-sizing: border-box;
        }}
        .page-flow > .table-scroll,
        .page-flow > .box-content,
        .page-body > .table-scroll,
        .page-body > .box-content,
        .page-body-flex > .table-scroll,
        .page-body-flex > .box-content {{
            flex: 0 0 auto;
            min-height: 0;
            height: auto !important;
            max-height: none !important;
            overflow: visible !important;
            flex-shrink: 0 !important;
        }}
        .page-body > .section-box:last-of-type,
        .page-body > .content-box:last-of-type,
        .page-body > .report-box:last-of-type,
        .page-body > .box-content.autofit-box:last-of-type,
        .page-body-flex > .section-box:last-of-type,
        .page-body-flex > .content-box:last-of-type,
        .page-body-flex > .report-box:last-of-type,
        .page-body-flex > .box-content.autofit-box:last-of-type,
        .autofit-page-body > .box-content.autofit-box:last-of-type {{
            flex-grow: var(--a4-last-box-grow, 0);
        }}
        .page.has-absolute-footer {{
            padding-bottom: calc(18mm + 12mm);
        }}
        .liability-box {{
            overflow: visible !important;
            max-height: none !important;
            min-height: 0;
            height: auto !important;
            flex-shrink: 0 !important;
            padding-bottom: 10px !important;
            page-break-inside: avoid;
            break-inside: avoid;
        }}
        .autofit-box:not(.sign-table):not(table.sign-table),
        .section-box:not(.sign-table),
        .content-box:not(.sign-table),
        .report-box:not(.sign-table),
        [data-autofit]:not(.sign-table):not(table.sign-table):not([data-autofit="signatures"]) {{
            overflow: visible !important;
            height: auto !important;
            max-height: none !important;
            flex-shrink: 0 !important;
            padding-bottom: 10px !important;
            box-sizing: border-box;
        }}
        .photo-annex {{ page-break-before: always; overflow: hidden; }}
        .photo-annex .header-box {{ min-height: 72px; margin-bottom: 3mm; padding-bottom: 3px; }}
        .photo-annex .header-logo img {{ height: 64px; max-width: 72px; }}
        .photo-annex .section-badge {{ margin: 0 auto 3mm auto; padding: 3px 14px; }}
        .photo-grid {{
            display: grid;
            grid-template-columns: 1fr 1fr;
            grid-template-rows: repeat(3, auto);
            gap: 4mm;
            align-items: start;
            overflow: hidden;
            width: 100%;
            margin-bottom: 8mm; /* هامش أمان فوق التذييل */
            box-sizing: border-box;
        }}
        .photo-card {{
            width: 100%; max-width: 100%; margin-bottom: 0; text-align: center; overflow: hidden;
            break-inside: avoid; page-break-inside: avoid;
            box-sizing: border-box;
        }}
        .photo-card img {{
            width: 100%; max-width: 100%; height: 58mm; max-height: 58mm; object-fit: contain;
            display: block; margin: 0 auto;
            border: 1.5px solid #1b4332; border-radius: 4px; background: #fff;
        }}
        /* جدول معد التقرير — قواعد أولية؛ القاعدة النهائية بعد OFFICIAL تتفوق على page-p3/page-flow */
        table.sign-table {{
            display: table !important;
            table-layout: fixed !important;
            width: 100% !important;
            max-width: 100% !important;
            border-collapse: collapse !important;
            border-spacing: 0 !important;
            border: 1.5px solid #444 !important;
            outline: none !important;
            box-shadow: none !important;
            margin: 8px 0 0 0 !important;
            padding: 0 !important;
            background: #fff;
            direction: rtl !important;
            flex-shrink: 0 !important;
        }}
        table.sign-table col {{ width: auto !important; }}
        table.sign-table thead,
        table.sign-table tbody {{ display: table-row-group !important; }}
        table.sign-table tr {{ display: table-row !important; }}
        table.sign-table th,
        table.sign-table td {{
            display: table-cell !important;
            width: auto !important;
            padding: 8px 6px !important;
            box-sizing: border-box !important;
            vertical-align: top !important;
            text-align: center !important;
            border: 1.5px solid #444 !important;
            white-space: normal !important;
        }}
        table.sign-table th[colspan] {{ width: auto !important; }}
        .photo-card .photo-meta {{
            margin-top: 2px; font-weight: 600; font-size: 10.5px; line-height: 1.25;
            overflow: hidden; white-space: normal; max-height: 9mm;
        }}
        .logo-fallback {{
            border: 2px solid #1b4332; border-radius: 50%; width: 64px; height: 64px;
            display: flex; align-items: center; justify-content: center; margin: auto;
            font-weight: bold; color: #1b4332; line-height: 1.2; text-align: center; font-size: 10px;
        }}
        .header-logo img {{
            height: 72px; width: auto; max-width: 80px; object-fit: contain;
            display: block; margin: 0 auto;
        }}
        .header-Title {{ text-align: center; font-size: 12.5px; font-weight: 700; margin: 0 0 2mm 0; flex-shrink: 0; }}
        .header-box {{
            position: relative; display: flex; justify-content: space-between; align-items: center;
            min-height: 72px; border-bottom: 3px double #1b4332; padding-bottom: 4px;
            margin-bottom: 3mm; font-size: 11px; font-weight: 700; line-height: 1.35;
            flex-shrink: 0;
        }}
        .header-right {{ width: 36%; text-align: right; }}
        .header-center {{ width: 36%; text-align: center; }}
        .header-logo {{
            position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%);
            display: flex; justify-content: center; align-items: center; margin: 0;
        }}
        .section-badge {{
            background: #d8f3dc; border: 1.5px solid #1b4332; border-radius: 6px;
            padding: 3px 18px; font-weight: 700; font-size: 12.5px; display: table;
            margin: 3mm auto; text-align: center; color: #1b4332;
        }}
        table {{ width: 100%; border-collapse: collapse; margin-bottom: 3mm; font-size: 11.5px; }}
        th, td {{ border: 1.5px solid #444; padding: 4px 6px; text-align: center; font-size: 11.5px; font-weight: 600; }}
        th {{ font-weight: 700; background-color: #d8f3dc; color: #1b4332; }}
        table.accident-info-table {{
            width: 100%;
            table-layout: fixed;
        }}
        table.accident-info-table th,
        table.accident-info-table td {{
            word-break: normal;
            overflow-wrap: normal;
            padding-left: 3px;
            padding-right: 3px;
            text-align: center;
            vertical-align: middle;
            box-sizing: border-box;
        }}
        table.accident-info-table th {{ white-space: normal; }}
        table.accident-info-table th:nth-child(1),
        table.accident-info-table td:nth-child(1) {{ width: 12%; }}
        table.accident-info-table td:nth-child(1) {{ white-space: nowrap; }}
        table.accident-info-table th:nth-child(2),
        table.accident-info-table td:nth-child(2) {{ width: 10.5%; }}
        table.accident-info-table td:nth-child(2) {{ white-space: nowrap; }}
        table.accident-info-table th:nth-child(3),
        table.accident-info-table td:nth-child(3) {{ width: 8.5%; }}
        table.accident-info-table td:nth-child(3) {{ white-space: nowrap; }}
        table.accident-info-table th:nth-child(4),
        table.accident-info-table td:nth-child(4) {{ width: 14%; }}
        table.accident-info-table th:nth-child(5),
        table.accident-info-table td:nth-child(5) {{ width: 8.5%; }}
        table.accident-info-table th:nth-child(6),
        table.accident-info-table td:nth-child(6) {{ width: 10%; }}
        table.accident-info-table th:nth-child(7),
        table.accident-info-table td:nth-child(7) {{ width: 9.5%; }}
        table.accident-info-table th:nth-child(8),
        table.accident-info-table td:nth-child(8) {{ width: 9.5%; }}
        table.accident-info-table th:nth-child(9),
        table.accident-info-table td:nth-child(9) {{ width: 17.5%; }}
        .box-content {{
            border: 1.5px solid #444; padding: var(--a4-box-pad, 14px); font-size: 15px; font-weight: bold;
            line-height: 1.9; text-align: right; margin-bottom: var(--a4-box-margin, 16px); min-height: 72px;
        }}
        .box-content.autofit-box,
        .box-content.section-box,
        .box-content.content-box,
        .box-content.report-box {{
            font-size: var(--shared-box-font, 13.5px) !important;
            line-height: var(--shared-line-height, 1.60) !important;
            min-height: 0;
            padding: var(--shared-box-pad, 14px) !important;
            margin-bottom: var(--section-gap, 10px) !important;
        }}
        .page-flow .section-badge {{
            margin: 6px auto 8px auto;
            padding: var(--a4-badge-pad-y, 5px) 18px;
        }}
        .page-flow .section-badge + .section-badge,
        .page-flow .section-badge + .badge-sub {{
            margin-top: 10px !important;
        }}
        .box-content.liability-box {{
            overflow: visible !important;
            max-height: none !important;
            min-height: 0;
            height: auto !important;
            flex-shrink: 0 !important;
            padding: 5px 9px !important;
            font-size: 10px !important;
            line-height: 1.36 !important;
        }}
        .page-num {{ display: none !important; }}
        .footer-page-num {{ display: none !important; }}
        .header-Title, .header-box {{
            flex-shrink: 0;
        }}
        .official-page-footer, .official-footer, .page-footer, .footer {{
            position: relative; bottom: auto; left: auto; right: auto;
            width: 100%; margin-top: auto; padding-top: 2mm; flex-shrink: 0;
            box-sizing: border-box; direction: rtl;
            page-break-inside: avoid; break-inside: avoid; page-break-before: avoid; break-before: avoid;
            -webkit-print-color-adjust: exact; print-color-adjust: exact;
        }}
        .official-footer-line-primary {{
            width: 100%; height: 0; border-top: 2.2px solid #1b4332 !important; margin: 0;
        }}
        .official-footer-line-secondary {{
            width: 100%; height: 0; border-top: 0.9px solid #1b4332 !important;
            margin-top: 2.5px; margin-bottom: 5px;
        }}
        .official-footer-meta {{
            display: flex; justify-content: space-between; align-items: center;
            font-size: 11.5px; font-weight: 700; color: #111827 !important;
            line-height: 1.3; padding: 0 2px;
        }}
        .footer-col-right {{ text-align: right; flex: 1; }}
        .footer-col-center {{
            text-align: center; flex: 0 0 auto; font-size: 10.5px; font-weight: 600;
            color: #1b4332 !important; padding: 0 12px;
        }}
        .footer-col-left {{ text-align: left; flex: 1; }}
        .road-sign {{
            background: #2d6a4f; color: white; border: 3px solid white; outline: 3px solid #2d6a4f;
            border-radius: 8px; padding: 10px 18px; font-weight: bold; font-size: 15px; display: inline-block; margin-bottom: 25px;
        }}
        .table-scroll {{ width: 100%; max-width: 100%; }}
        /* === الصفحة الأولى فقط: توزيع رأسي مرن وتوسعة الجداول حسب الكثافة === */
        .page-p1 {{
            display: flex !important;
            flex-direction: column !important;
            justify-content: space-between !important;
        }}
        .page-p1 .page-1-content,
        .page-p1 .p1-body-flex {{
            flex: 1 1 auto !important;
            display: flex !important;
            flex-direction: column !important;
            justify-content: space-evenly !important;
            gap: 0 !important;
            padding: 0 !important;
            min-height: 0 !important;
            overflow: hidden !important;
        }}
        .page-p1 .p1-section-group {{
            flex: 0 0 auto !important;
            min-height: 0 !important;
        }}
        .page-p1.p1-expand-comfort table:not(.sign-table) th,
        .page-p1.p1-expand-comfort table:not(.sign-table) td,
        .page-p1.p1-expand-comfort .p1-section-group th,
        .page-p1.p1-expand-comfort .p1-section-group td {{
            padding: 14px 8px !important;
            line-height: 1.75 !important;
            font-size: 13.75px !important;
        }}
        .page-p1.p1-expand-comfort .section-badge {{
            padding: 7px 24px !important;
            margin-bottom: 10px !important;
            font-size: 13px !important;
        }}
        .page-p1.p1-expand-mid table:not(.sign-table) th,
        .page-p1.p1-expand-mid table:not(.sign-table) td,
        .page-p1.p1-expand-mid .p1-section-group th,
        .page-p1.p1-expand-mid .p1-section-group td {{
            padding: 9px 6px !important;
            line-height: 1.5 !important;
            font-size: 12.5px !important;
        }}
        .page-p1.p1-expand-mid .section-badge {{
            padding: 5px 18px !important;
            margin-bottom: 6px !important;
            font-size: 12.5px !important;
        }}
        .page-p1.p1-expand-tight .page-1-content,
        .page-p1.p1-expand-tight .p1-body-flex {{
            justify-content: flex-start !important;
            gap: 2mm !important;
        }}
        .page-p1.p1-expand-tight table:not(.sign-table) th,
        .page-p1.p1-expand-tight table:not(.sign-table) td,
        .page-p1.p1-expand-tight .p1-section-group th,
        .page-p1.p1-expand-tight .p1-section-group td {{
            padding: 5px 5px !important;
            line-height: 1.35 !important;
            font-size: 11px !important;
        }}
        .page-p1.p1-expand-tight .section-badge {{
            padding: 3px 14px !important;
            margin-bottom: 4px !important;
            font-size: 12px !important;
        }}
        /* === توزيع الصفحة الثالثة ومساحة التوقيع والختم الرسمي === */
        .page-p3 .p3-body-flex {{
            flex: 1 1 auto !important;
            display: flex !important;
            flex-direction: column !important;
            justify-content: space-between !important;
            padding: 4mm 0 7mm 0 !important;
            min-height: 0 !important;
        }}
        .page-p3 table:not(.sign-table) th {{
            padding: 8px 10px !important;
            font-size: 13px !important;
            text-align: center !important;
        }}
        .page-p3 table:not(.sign-table) td {{
            padding: 10px 12px !important;
            font-size: 12.5px !important;
            line-height: 1.75 !important;
        }}
        .page-p3 table.sign-table th,
        .page-p3 table.sign-table td {{
            padding: 8px 6px !important;
        }}
        .page-p3 th.actions-title {{
            text-align: center !important;
        }}
        /* خلية الإجراءات: يمين/RTL دون تأثر بـ td center العامة */
        .page-p3 td.actions-body,
        .page-p3 table.actions-table td.actions-body {{
            direction: rtl !important;
            text-align: right !important;
            padding: 10px 14px !important;
            min-height: 18mm !important;
            height: auto !important;
            vertical-align: top !important;
            line-height: 1.75 !important;
        }}
        .page-p3 td.actions-body.autofit-box {{
            font-size: var(--shared-box-font, 13.5px) !important;
            overflow: hidden;
            direction: rtl !important;
            text-align: right !important;
            padding: 10px 14px !important;
            line-height: 1.75 !important;
        }}
        .page-p3 td.actions-body .action-item {{
            display: block !important;
            direction: rtl !important;
            text-align: right !important;
            line-height: 1.75 !important;
            margin: 0 0 4px 0 !important;
            padding-right: 1.5em !important;
            text-indent: -1.5em !important;
            white-space: normal !important;
        }}
        .page-p3 td.actions-body .action-item:last-child {{
            margin-bottom: 0 !important;
        }}
        .page-p3 table.sign-table tr.sig-row td {{
            height: 28mm !important;
            min-height: 28mm !important;
            vertical-align: top !important;
            padding: 8px 6px !important;
        }}
        .page-p1 > .official-page-footer,
        .page-p3 > .official-page-footer {{
            margin-top: 0 !important;
            flex-shrink: 0 !important;
        }}
        @media screen {{
            html, body,
            .report-viewport, .report-sheet, .report-wrapper,
            .print-container, .pages-wrapper, .preview-container {{
                display: block !important;
                height: auto !important;
                max-height: none !important;
                overflow: visible !important;
            }}
            .page, .report-page, .a4-page {{
                width: 210mm !important; min-width: 210mm !important; max-width: 210mm !important;
                min-height: 295mm !important; height: auto !important; max-height: none !important;
                margin: 0 auto 20px auto !important;
                overflow: visible !important;
                transform: none !important;
                display: flex !important; flex-direction: column !important;
                justify-content: space-between !important; box-sizing: border-box !important;
                flex-shrink: 0 !important;
            }}
            .photo-annex, .photo-annex .photo-card, .photo-annex .photo-meta {{
                overflow: visible; max-height: none;
            }}
            .table-scroll, table, .table-scroll table, .box-content, .header-box {{
                width: 100% !important; max-width: 100% !important; box-sizing: border-box;
            }}
            table, .table-scroll table {{ table-layout: fixed; }}
            th, td {{
                white-space: normal; overflow-wrap: anywhere; word-break: break-word;
            }}
        }}
        @media screen and (max-width: 768px) {{
            html, body,
            .report-viewport, .report-sheet, .report-wrapper,
            .print-container, .pages-wrapper, .preview-container {{
                display: block !important;
                height: auto !important;
                max-height: none !important;
                overflow: visible !important;
            }}
            .report-viewport {{ width: 100%; max-width: none; }}
            .page, .report-page, .a4-page {{
                width: 210mm !important; min-width: 210mm !important; max-width: 210mm !important;
                min-height: 295mm !important; height: auto !important; max-height: none !important;
                margin: 0 auto 20px auto !important;
                overflow: visible !important;
                transform: none !important;
                display: flex !important; flex-direction: column !important;
                justify-content: space-between !important; box-sizing: border-box !important;
                flex-shrink: 0 !important;
            }}
            .page-flow {{ justify-content: space-between; }}
            .table-scroll, table, .table-scroll table {{
                table-layout: fixed; width: 100% !important; max-width: 100% !important;
            }}
            th, td {{
                white-space: normal; overflow-wrap: anywhere; word-break: break-word;
            }}
        }}
        @media print {{
            *, *::before, *::after {{
                box-sizing: border-box !important;
            }}
            html, body {{
                width: 100% !important;
                height: auto !important; max-height: none !important;
                display: block !important; overflow: visible !important;
                overflow-x: hidden !important;
                background: #ffffff !important; margin: 0 !important; padding: 0 !important;
                -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important;
            }}
            body > div:not(.bayyinah-print-bar),
            .report-viewport, .report-sheet,
            .report-wrapper, .print-container, .pages-wrapper, .preview-container {{
                margin: 0 !important; padding: 0 !important; gap: 0 !important;
                border: none !important; box-shadow: none !important;
                background: transparent !important;
                display: block !important;
                height: auto !important; max-height: none !important;
                overflow: visible !important;
                width: 100% !important; max-width: 100% !important;
                min-width: 0 !important;
            }}
            button, .no-print, .stButton, .stDownloadButton {{
                display: none !important;
            }}
            .report-viewport, .report-sheet {{
                overflow: visible !important; height: auto !important; max-height: none !important;
                width: 100% !important; max-width: 100% !important; display: block !important;
                margin: 0 auto !important; padding: 0 !important;
            }}
            .a4-sheet, .page, .a4-page, .report-page {{
                width: 210mm !important;
                max-width: 210mm !important;
                min-width: 210mm !important;
                height: 295mm !important;
                min-height: 295mm !important;
                max-height: 295mm !important;
                margin: 0 !important;
                padding: 7mm 11mm 6mm 11mm !important;
                box-sizing: border-box !important;
                overflow: hidden !important;
                border: none !important;
                box-shadow: none !important;
                position: relative !important;
                display: flex !important;
                flex-direction: column !important;
                justify-content: space-between !important;
                page-break-after: always !important;
                break-after: page !important;
                page-break-inside: avoid !important;
                break-inside: avoid !important;
                transform: none !important;
                flex-shrink: 0 !important;
            }}
            .page.page-p3,
            .a4-sheet.page-p3 {{
                height: auto !important;
                min-height: 295mm !important;
                max-height: none !important;
                overflow: visible !important;
                padding: 7mm 11mm 6mm 11mm !important;
            }}
            .page.photo-annex,
            .a4-sheet.photo-annex {{
                height: 295mm !important;
                min-height: 295mm !important;
                max-height: 295mm !important;
                overflow: hidden !important;
                padding: 7mm 11mm 6mm 11mm !important;
            }}
            .sign-block,
            .page-p3 .sign-block,
            table.sign-table {{
                break-inside: avoid !important;
                page-break-inside: avoid !important;
            }}
            .a4-sheet.page-p2,
            .page.page-p2 {{
                overflow: hidden !important;
                height: 295mm !important;
                min-height: 295mm !important;
                max-height: 295mm !important;
                padding: 7mm 11mm 6mm 11mm !important;
            }}
            .page-p2 .header-box {{
                margin-bottom: 2mm !important;
            }}
            .page-p2 .section-badge {{
                margin: 2px auto 1px auto !important;
                padding: 2px 12px !important;
                font-size: 11px !important;
            }}
            .page-p2 .a4-sheet-body,
            .page-p2 .page-body {{
                overflow: hidden !important;
                gap: 1px !important;
            }}
            .page-p2 .a4-keep-together,
            .page-p2 .liability-section,
            .page-p2 .p2-section {{
                page-break-inside: auto !important;
                break-inside: auto !important;
            }}
            .page-p2 .box-content,
            .page-p2 .results-box,
            .page-p2 .how-happened-box,
            .page-p2 .liability-box,
            .page-p2 .box-content.liability-box {{
                font-size: 9.4px !important;
                line-height: 1.28 !important;
                padding: 4px 8px !important;
                overflow: hidden !important;
                margin-bottom: 1px !important;
            }}
            .page-p2 .liability-heading,
            .page-p2 .liability-reason,
            .page-p2 .liability-admin-note,
            .page-p2 .liability-owner-solidarity,
            .page-p2 .liability-block,
            .page-p2 .liability-preamble {{
                margin: 1px 0 !important;
                font-size: 9.4px !important;
                line-height: 1.28 !important;
            }}
            .header-Title {{
                margin: 0 0 2mm 0 !important;
                padding-top: 0 !important;
                font-size: 12.5px !important;
                line-height: 1.3 !important;
            }}
            .header-box {{
                min-height: 72px !important;
                margin-bottom: 3mm !important;
                padding-bottom: 4px !important;
                font-size: 11px !important;
                line-height: 1.3 !important;
                width: 100% !important;
                max-width: 100% !important;
                box-sizing: border-box !important;
            }}
            .header-right, .header-center {{
                width: 34% !important;
                max-width: 34% !important;
                min-width: 0 !important;
                overflow-wrap: anywhere !important;
                word-break: break-word !important;
            }}
            .header-logo {{
                position: absolute !important;
                left: 50% !important;
                top: 50% !important;
                transform: translate(-50%, -50%) !important;
                max-width: 22% !important;
            }}
            .header-logo img {{
                height: 64px !important;
                max-width: 72px !important;
            }}
            .section-badge {{
                page-break-after: avoid !important;
                break-after: avoid !important;
                margin: 3mm auto !important;
                padding: 3px 14px !important;
                max-width: 100% !important;
                box-sizing: border-box !important;
                font-size: 12px !important;
            }}
            .section-badge + .section-badge,
            .section-badge + .badge-sub,
            .badge-sub {{
                margin-top: 10px !important;
            }}
            .a4-keep-together,
            .liability-section {{
                page-break-inside: avoid !important;
                break-inside: avoid !important;
                width: 100% !important;
                max-width: 100% !important;
            }}
            .page-p2 .a4-keep-together,
            .page-p2 .liability-section,
            .page-p2 .p2-section {{
                page-break-inside: auto !important;
                break-inside: auto !important;
            }}
            .section-badge + .box-content,
            .section-badge + .a4-keep-together,
            .section-badge + * {{
                page-break-before: avoid !important;
                break-before: avoid !important;
            }}
            .page-p2 .section-badge + .box-content,
            .page-p2 .section-badge + * {{
                page-break-before: auto !important;
                break-before: auto !important;
            }}
            .table-scroll,
            table,
            .table-scroll table,
            .box-content,
            .header-box,
            .photo-grid,
            .official-page-footer {{
                width: 100% !important;
                max-width: 100% !important;
                min-width: 0 !important;
                box-sizing: border-box !important;
            }}
            .table-scroll {{
                overflow: visible !important;
            }}
            table:not(.sign-table), .table-scroll table:not(.sign-table) {{
                table-layout: fixed !important;
                width: 100% !important;
                max-width: 100% !important;
                border-collapse: collapse !important;
            }}
            th, td {{
                white-space: normal !important;
                overflow-wrap: anywhere !important;
                word-break: break-word !important;
                max-width: 100% !important;
                box-sizing: border-box !important;
            }}
            .official-page-footer, .official-footer, .page-footer, .footer {{
                width: 100% !important;
                max-width: 100% !important;
                overflow: visible !important;
                box-sizing: border-box !important;
                padding-left: 0 !important;
                padding-right: 0 !important;
            }}
            .official-footer-meta {{
                width: 100% !important;
                max-width: 100% !important;
                gap: 4px !important;
                box-sizing: border-box !important;
            }}
            .footer-col-right, .footer-col-left, .footer-col-center {{
                min-width: 0 !important;
                overflow-wrap: anywhere !important;
                word-break: break-word !important;
            }}
            .box-content, .box-content.liability-box, .liability-box,
            .autofit-box:not(.sign-table):not(table.sign-table),
            .section-box:not(.sign-table), .content-box:not(.sign-table), .report-box:not(.sign-table),
            .results-box, .how-happened-box,
            [data-autofit]:not(.sign-table):not(table.sign-table):not([data-autofit="signatures"]),
            td.actions-body {{
                overflow: visible !important;
                max-height: none !important;
                min-height: 0 !important;
                height: auto !important;
                flex-shrink: 0 !important;
                padding-bottom: 10px !important;
                page-break-inside: avoid !important;
                break-inside: avoid !important;
            }}
            .a4-sheet:last-of-type, .page:last-of-type, .a4-page:last-of-type, .report-page:last-of-type,
            .report-sheet > .a4-sheet:last-child, .report-sheet > .report-page:last-child {{
                page-break-after: auto !important; break-after: auto !important;
            }}
            .a4-sheet table:not(.sign-table), .page table:not(.sign-table), .report-page table:not(.sign-table), .a4-page table:not(.sign-table), .box-content {{
                margin-bottom: 3mm !important;
            }}
            .table-scroll {{ overflow: visible !important; max-width: 100% !important; width: 100% !important; }}
            table:not(.sign-table), .table-scroll, .table-scroll table:not(.sign-table), .box-content, .header-box, .photo-grid {{
                width: 100% !important; max-width: 100% !important; min-width: 0 !important;
                box-sizing: border-box !important; border-collapse: collapse;
            }}
            table:not(.sign-table), .table-scroll table:not(.sign-table) {{ border: 1px solid #000; }}
            th, td {{ border: 1px solid #000 !important; }}
            .report-sheet .header-Title,
            .report-sheet .section-badge {{
                font-size: 12.5px !important; font-weight: 700;
            }}
            .report-sheet .box-content:not(.autofit-box),
            .report-sheet .header-box,
            .report-sheet .photo-meta,
            .report-sheet p,
            .report-sheet li {{
                font-size: 11.5px !important; font-weight: 600;
            }}
            .a4-sheet .section-box,
            .page .section-box,
            .page .content-box,
            .page .report-box,
            .page .box-content.autofit-box,
            .a4-page .section-box,
            .a4-page .content-box,
            .a4-page .report-box,
            .a4-page .box-content.autofit-box {{
                font-size: 11.5px !important;
                line-height: 1.5 !important;
                font-weight: 600;
            }}
            .page .statute-quote,
            .page .statute-line,
            .a4-page .statute-quote,
            .a4-page .statute-line {{
                font-size: 11px !important;
                color: #1d4e89 !important;
            }}
            .report-sheet th,
            .report-sheet td {{ font-size: 11.5px !important; font-weight: 600; }}
            .report-sheet th {{ font-weight: 700; }}
            .photo-grid {{
                gap: 4mm !important;
                margin-bottom: 8mm !important;
            }}
            .photo-card img {{
                height: 58mm !important;
                max-height: 58mm !important;
                width: 100% !important;
                object-fit: contain !important;
            }}
            .footer-page-num {{
                display: none !important;
            }}
            table.sign-table {{
                display: table !important;
                table-layout: fixed !important;
                width: 100% !important;
                max-width: 100% !important;
                border-collapse: collapse !important;
                border-spacing: 0 !important;
                border: 1px solid #000 !important;
                outline: none !important;
                box-shadow: none !important;
                margin: 8px 0 0 0 !important;
                padding: 0 !important;
                direction: rtl !important;
                page-break-inside: avoid !important;
                break-inside: avoid !important;
            }}
            table.sign-table col {{ width: auto !important; }}
            table.sign-table thead,
            table.sign-table tbody {{ display: table-row-group !important; }}
            table.sign-table tr {{
                display: table-row !important;
                page-break-inside: avoid !important;
                break-inside: avoid !important;
            }}
            table.sign-table th,
            table.sign-table td {{
                display: table-cell !important;
                width: auto !important;
                padding: 8px 6px !important;
                border: 1px solid #000 !important;
                vertical-align: top !important;
                text-align: center !important;
                page-break-inside: avoid !important;
                break-inside: avoid !important;
                page-break-after: avoid !important;
            }}
            table.sign-table th[colspan] {{ width: auto !important; }}
            .page-flow {{ justify-content: space-between !important; }}
            .page-body, .page-body-flex, .autofit-page-body {{
                flex: 1 0 auto !important;
                min-height: 0 !important;
                height: auto !important;
                max-height: none !important;
                overflow: visible !important;
            }}
            .page-flow .section-badge {{ margin: 4px auto !important; }}
            .page-flow table:not(.sign-table) th,
            .page-flow table:not(.sign-table) td {{ padding: 4px 7px !important; }}
            .page-flow table.sign-table th,
            .page-flow table.sign-table td {{
                display: table-cell !important;
                width: auto !important;
                padding: 8px 6px !important;
            }}
            .official-page-footer, .official-footer, .page-footer, .footer {{
                position: relative !important;
                bottom: auto !important;
                left: auto !important;
                right: auto !important;
                width: 100% !important;
                margin-top: auto !important;
                padding-top: 6mm !important;
                flex-shrink: 0 !important;
                page-break-before: avoid !important;
                break-before: avoid !important;
            }}
            .photo-annex {{
                overflow: hidden !important;
                height: 295mm !important;
                max-height: 295mm !important;
                min-height: 295mm !important;
                padding: 7mm 11mm 6mm 11mm !important;
                width: 210mm !important;
                max-width: 210mm !important;
                box-sizing: border-box !important;
            }}
            .photo-annex .photo-card, .photo-annex .photo-meta {{ overflow: hidden; }}
            .photo-annex .header-logo img {{ height: 64px; max-width: 72px; }}
            .header-logo img {{ height: 64px; max-width: 72px; }}
            .page-p1 .page-1-content,
            .page-p1 .p1-body-flex {{
                flex: 1 1 auto !important;
                display: flex !important;
                flex-direction: column !important;
                justify-content: space-evenly !important;
                gap: 0 !important;
                padding: 0 !important;
                min-height: 0 !important;
                overflow: hidden !important;
            }}
            .page-p1.p1-expand-comfort table:not(.sign-table) th,
            .page-p1.p1-expand-comfort table:not(.sign-table) td {{
                padding: 14px 8px !important;
                line-height: 1.75 !important;
                font-size: 13.75px !important;
            }}
            .page-p1.p1-expand-comfort .section-badge {{
                padding: 7px 24px !important;
                margin-bottom: 10px !important;
                font-size: 13px !important;
            }}
            .page-p1.p1-expand-mid table:not(.sign-table) th,
            .page-p1.p1-expand-mid table:not(.sign-table) td {{
                padding: 9px 6px !important;
                line-height: 1.5 !important;
                font-size: 12.5px !important;
            }}
            .page-p1.p1-expand-tight .page-1-content,
            .page-p1.p1-expand-tight .p1-body-flex {{
                justify-content: flex-start !important;
                gap: 2mm !important;
            }}
            .page-p1.p1-expand-tight table:not(.sign-table) th,
            .page-p1.p1-expand-tight table:not(.sign-table) td {{
                padding: 5px 5px !important;
                line-height: 1.35 !important;
                font-size: 11px !important;
            }}
            .page-p3 .p3-body-flex {{
                flex: 1 1 auto !important;
                display: flex !important;
                flex-direction: column !important;
                justify-content: space-between !important;
                padding: 2mm 0 2mm 0 !important;
                min-height: 0 !important;
                overflow: visible !important;
            }}
            .page-p3 table:not(.sign-table) th {{
                padding: 8px 10px !important;
                font-size: 13px !important;
                text-align: center !important;
            }}
            .page-p3 table:not(.sign-table) td {{
                padding: 10px 12px !important;
                font-size: 12.5px !important;
                line-height: 1.75 !important;
            }}
            .page-p3 th.actions-title {{
                text-align: center !important;
            }}
            .page-p3 td.actions-body,
            .page-p3 table.actions-table td.actions-body {{
                direction: rtl !important;
                text-align: right !important;
                padding: 10px 14px !important;
                min-height: 18mm !important;
                height: auto !important;
                vertical-align: top !important;
                line-height: 1.75 !important;
            }}
            .page-p3 td.actions-body.autofit-box {{
                font-size: var(--shared-box-font, 13.5px) !important;
                overflow: hidden !important;
                direction: rtl !important;
                text-align: right !important;
                padding: 10px 14px !important;
                line-height: 1.75 !important;
            }}
            .page-p3 td.actions-body .action-item {{
                display: block !important;
                direction: rtl !important;
                text-align: right !important;
                line-height: 1.75 !important;
                margin: 0 0 4px 0 !important;
                padding-right: 1.5em !important;
                text-indent: -1.5em !important;
                white-space: normal !important;
            }}
            .page-p3 td.actions-body .action-item:last-child {{
                margin-bottom: 0 !important;
            }}
            .page-p3 table.sign-table tr.sig-row td {{
                height: 28mm !important;
                min-height: 28mm !important;
                vertical-align: top !important;
                padding: 8px 6px !important;
            }}
            .page-p1 > .official-page-footer,
            .page-p3 > .official-page-footer {{
                margin-top: 0 !important;
                flex-shrink: 0 !important;
            }}
        }}
        {page_number_css}
        {OFFICIAL_A4_HIGH_CONTRAST_CSS}
        /* PAGE-1 ONLY: يتفوق على OFFICIAL دون لمس الصفحة 2 وما بعدها */
        .a4-sheet.page-p1 .page-1-content,
        .a4-sheet.page-p1 .p1-body-flex {{
            flex: 1 1 auto !important;
            display: flex !important;
            flex-direction: column !important;
            justify-content: space-evenly !important;
            min-height: 0 !important;
            overflow: hidden !important;
        }}
        .a4-sheet.page-p1.p1-expand-comfort table:not(.sign-table) th,
        .a4-sheet.page-p1.p1-expand-comfort table:not(.sign-table) td {{
            padding: 14px 8px !important;
            line-height: 1.75 !important;
            font-size: 13.75px !important;
        }}
        .a4-sheet.page-p1.p1-expand-comfort .section-badge {{
            padding: 7px 24px !important;
            margin-bottom: 10px !important;
            font-size: 13px !important;
        }}
        .a4-sheet.page-p1.p1-expand-mid table:not(.sign-table) th,
        .a4-sheet.page-p1.p1-expand-mid table:not(.sign-table) td {{
            padding: 9px 6px !important;
            line-height: 1.5 !important;
            font-size: 12.5px !important;
        }}
        .a4-sheet.page-p1.p1-expand-tight .page-1-content,
        .a4-sheet.page-p1.p1-expand-tight .p1-body-flex {{
            justify-content: flex-start !important;
        }}
        .a4-sheet.page-p1.p1-expand-tight table:not(.sign-table) th,
        .a4-sheet.page-p1.p1-expand-tight table:not(.sign-table) td {{
            padding: 5px 5px !important;
            line-height: 1.35 !important;
            font-size: 11px !important;
        }}
        @media print {{
            .a4-sheet.page-p1 .page-1-content,
            .a4-sheet.page-p1 .p1-body-flex {{
                flex: 1 1 auto !important;
                display: flex !important;
                flex-direction: column !important;
                justify-content: space-evenly !important;
                min-height: 0 !important;
                overflow: hidden !important;
            }}
            .a4-sheet.page-p1.p1-expand-comfort table:not(.sign-table) th,
            .a4-sheet.page-p1.p1-expand-comfort table:not(.sign-table) td {{
                padding: 14px 8px !important;
                line-height: 1.75 !important;
                font-size: 13.75px !important;
            }}
            .a4-sheet.page-p1.p1-expand-comfort .section-badge {{
                padding: 7px 24px !important;
                margin-bottom: 10px !important;
                font-size: 13px !important;
            }}
            .a4-sheet.page-p1.p1-expand-mid table:not(.sign-table) th,
            .a4-sheet.page-p1.p1-expand-mid table:not(.sign-table) td {{
                padding: 9px 6px !important;
                line-height: 1.5 !important;
                font-size: 12.5px !important;
            }}
            .a4-sheet.page-p1.p1-expand-tight .page-1-content,
            .a4-sheet.page-p1.p1-expand-tight .p1-body-flex {{
                justify-content: flex-start !important;
            }}
            .a4-sheet.page-p1.p1-expand-tight table:not(.sign-table) th,
            .a4-sheet.page-p1.p1-expand-tight table:not(.sign-table) td {{
                padding: 5px 5px !important;
                line-height: 1.35 !important;
                font-size: 11px !important;
            }}
        }}
        /* === SIGN_TABLE_FINAL: يتفوق على page-p3 / page-flow / OFFICIAL لمنع فراغ يسار وإطار مزدوج === */
        table.sign-table {{
            display: table !important;
            table-layout: fixed !important;
            width: 100% !important;
            max-width: 100% !important;
            min-width: 100% !important;
            border-collapse: collapse !important;
            border-spacing: 0 !important;
            border: 1.5px solid #000 !important;
            outline: none !important;
            box-shadow: none !important;
            margin: 8px 0 0 0 !important;
            padding: 0 !important;
            direction: rtl !important;
            background: #fff !important;
            flex: 0 0 auto !important;
            height: auto !important;
            max-height: none !important;
            overflow: visible !important;
            transform: none !important;
        }}
        table.sign-table col {{ width: auto !important; }}
        table.sign-table thead,
        table.sign-table tbody {{ display: table-row-group !important; width: auto !important; }}
        table.sign-table tr {{ display: table-row !important; width: auto !important; }}
        table.sign-table th,
        table.sign-table td {{
            display: table-cell !important;
            width: auto !important;
            padding: 8px 6px !important;
            box-sizing: border-box !important;
            vertical-align: top !important;
            text-align: center !important;
            border: 1px solid #000 !important;
            background-clip: padding-box !important;
            white-space: normal !important;
            height: auto !important;
            max-height: none !important;
            overflow: visible !important;
            float: none !important;
            position: static !important;
        }}
        table.sign-table th[colspan] {{
            width: auto !important;
        }}
        table.sign-table tr.sig-row td {{
            height: 28mm !important;
            min-height: 28mm !important;
            padding: 8px 6px !important;
        }}
    
</style>
    <script>
    function _a4CollectSheets() {{
      var sheet = document.querySelector(".report-sheet") || document.body;
      return sheet.querySelectorAll(".a4-sheet, .page.report-page, .a4-page");
    }}
    function numberA4Sheets() {{
      var pages = _a4CollectSheets();
      var total = pages.length;
      for (var i = 0; i < total; i++) {{
        var curNodes = pages[i].querySelectorAll(".a4-page-current");
        var totNodes = pages[i].querySelectorAll(".a4-page-total");
        for (var c = 0; c < curNodes.length; c++) curNodes[c].textContent = String(i + 1);
        for (var t = 0; t < totNodes.length; t++) totNodes[t].textContent = String(total);
      }}
    }}
    function fitReportFrame() {{
      var bar = document.querySelector(".no-print");
      var sheet = document.querySelector(".report-sheet");
      var height = 16;
      if (bar) height += bar.offsetHeight;
      if (sheet) {{
        var pageSum = 0;
        var pages = _a4CollectSheets();
        for (var i = 0; i < pages.length; i++) {{
          pageSum += Math.max(pages[i].offsetHeight || 0, pages[i].scrollHeight || 0) + 24;
        }}
        height += Math.max(sheet.scrollHeight || 0, pageSum);
      }} else {{
        height = Math.max(document.body.scrollHeight, document.documentElement.scrollHeight);
      }}
      if (window.frameElement) {{
        window.frameElement.style.height = Math.ceil(height) + "px";
        window.frameElement.style.overflow = "visible";
      }}
    }}
    function _a4PageOverflow(page, footer, safetyPx) {{
      if (!page) return 0;
      var pageBox = page.getBoundingClientRect();
      var limitBottom = pageBox.bottom - Math.max(8, safetyPx || 8);
      if (footer) {{
        var footerTop = footer.getBoundingClientRect().top;
        limitBottom = Math.min(limitBottom, footerTop - Math.max(8, safetyPx || 8));
      }}
      var overflow = 0;
      var kids = page.children;
      for (var i = 0; i < kids.length; i++) {{
        var el = kids[i];
        if (!el || el === footer) continue;
        if (el.classList && (
          el.classList.contains("official-page-footer") ||
          el.classList.contains("official-footer") ||
          el.classList.contains("page-footer") ||
          el.classList.contains("footer")
        )) continue;
        var bottom = el.getBoundingClientRect().bottom;
        overflow = Math.max(overflow, bottom - limitBottom);
        overflow = Math.max(overflow, el.scrollHeight - el.clientHeight);
      }}
      overflow = Math.max(overflow, page.scrollHeight - page.clientHeight);
      return overflow;
    }}
    function _a4CollectBalanceBoxes(page) {{
      return page.querySelectorAll(
        ".section-box, .content-box, .report-box, .box-content.autofit-box, .liability-box.autofit-box, [data-autofit]"
      );
    }}
    function _a4ApplySharedSpacing(page, padPx, sectionGap, badgeMargin, badgePadY) {{
      page.style.setProperty("--shared-box-pad", padPx.toFixed(2) + "px");
      page.style.setProperty("--section-gap", sectionGap.toFixed(2) + "px");
      page.style.setProperty("--a4-box-pad", padPx.toFixed(2) + "px");
      page.style.setProperty("--a4-box-margin", sectionGap.toFixed(2) + "px");
      page.style.setProperty("--a4-badge-margin", badgeMargin.toFixed(2) + "px");
      page.style.setProperty("--a4-badge-pad-y", badgePadY.toFixed(2) + "px");
      var body = page.querySelector(".page-body, .page-body-flex, .autofit-page-body");
      if (body) body.style.setProperty("gap", sectionGap.toFixed(2) + "px", "important");
      var boxes = _a4CollectBalanceBoxes(page);
      for (var i = 0; i < boxes.length; i++) {{
        if (boxes[i].classList && boxes[i].classList.contains("box-content")) {{
          boxes[i].style.setProperty("padding", padPx.toFixed(2) + "px", "important");
          boxes[i].style.setProperty("margin-bottom", sectionGap.toFixed(2) + "px", "important");
        }}
      }}
      var badges = page.querySelectorAll(".section-badge");
      for (var b = 0; b < badges.length; b++) {{
        badges[b].style.setProperty("margin", badgeMargin.toFixed(2) + "px auto", "important");
        badges[b].style.setProperty("padding", badgePadY.toFixed(2) + "px 25px", "important");
      }}
    }}
    function _a4ApplySharedFont(page, fontPx, lineHeight) {{
      page.style.setProperty("--shared-box-font", fontPx.toFixed(2) + "px");
      page.style.setProperty("--shared-line-height", String(lineHeight));
    }}
    function _a4SetLastBoxGrow(page, grow) {{
      page.style.setProperty("--a4-last-box-grow", String(grow));
      var boxes = page.querySelectorAll(
        ".page-body > .box-content.autofit-box, .page-body-flex > .box-content.autofit-box, .autofit-page-body > .box-content.autofit-box, .page-body > .section-box, .page-body-flex > .section-box"
      );
      for (var i = 0; i < boxes.length; i++) {{
        boxes[i].style.flexGrow = "0";
      }}
      if (boxes.length) {{
        boxes[boxes.length - 1].style.flexGrow = String(grow);
      }}
    }}
    function _a4UnlockTextBoxes(root) {{
      if (!root || !root.querySelectorAll) return;
      root.querySelectorAll("[data-autofit]").forEach(function(el) {{
        if (!el.getAttribute("data-oldfit")) {{
          el.setAttribute("data-oldfit", el.getAttribute("data-autofit") || "1");
        }}
        el.removeAttribute("data-autofit");
      }});
      root.querySelectorAll(
        ".box-content, .autofit-box, .section-box, .content-box, .report-box, .results-box, .how-happened-box, .liability-box, [data-oldfit], td.actions-body"
      ).forEach(function(el) {{
        if (el.classList && el.classList.contains("sign-table")) return;
        if (el.closest && el.closest("table.sign-table, .sign-table")) return;
        el.style.setProperty("height", "auto", "important");
        el.style.setProperty("max-height", "none", "important");
        el.style.setProperty("overflow", "visible", "important");
        el.style.setProperty("flex-shrink", "0", "important");
        el.style.setProperty("padding-bottom", "10px", "important");
      }});
    }}
    function autoBalanceReportPages() {{
      /* مساحة المحتوى داخل ورقة 297mm بهوامش 10mm: ~277mm صافية للتوازن */
      var pages = _a4CollectSheets();
      var initialBase = 11.5;
      var minFont = 10.5;
      var step = 0.25;
      var lineHeight = 1.5;
      document.documentElement.style.setProperty("--shared-box-font", initialBase.toFixed(2) + "px");
      document.documentElement.style.setProperty("--shared-line-height", String(lineHeight));
      for (var p = 0; p < pages.length; p++) {{
        var page = pages[p];
        if (!page || page.classList.contains("photo-annex")) continue;
        if (page.classList.contains("report-sheet") || page.classList.contains("report-viewport")) continue;
        if (page.classList.contains("page-p1")) continue;
        var isP2Page = page.classList.contains("page-p2");
        _a4UnlockTextBoxes(page);
        var footer = page.querySelector(".official-page-footer, .official-footer, .page-footer, .footer");
        if (footer) {{
          page.classList.remove("has-absolute-footer");
          footer.style.setProperty("flex-shrink", "0", "important");
        }}
        var boxes = page.querySelectorAll(
          ".box-content, .autofit-box, .section-box, .content-box, .report-box, .results-box, .how-happened-box, .liability-box, [data-oldfit], td.actions-body"
        );
        if (!boxes.length) continue;
        var ruler = document.createElement("div");
        ruler.style.cssText = "position:absolute;top:0;left:0;width:1px;height:255mm;visibility:hidden;pointer-events:none;";
        page.appendChild(ruler);
        var maxH = ruler.offsetHeight || 960;
        page.removeChild(ruler);
        page.style.setProperty("width", "210mm", "important");
        page.style.setProperty("height", "295mm", "important");
        page.style.setProperty("min-height", "295mm", "important");
        page.style.setProperty("max-height", "295mm", "important");
        page.style.setProperty("padding", "7mm 11mm 6mm 11mm", "important");
        page.style.setProperty("overflow", "hidden", "important");
        if (footer) footer.style.setProperty("margin-top", "auto", "important");
        var body = page.querySelector(".page-body, .page-body-flex, .autofit-page-body, .a4-sheet-body, .p1-body-flex, .p3-body-flex");
        var badges = page.querySelectorAll(".section-badge");
        function applyBalanceFont(fontPx) {{
          _a4SetLastBoxGrow(page, 0);
          _a4ApplySharedFont(page, fontPx, lineHeight);
          if (body) {{
            body.style.setProperty("gap", isP2Page ? "2px" : "4px", "important");
            body.style.setProperty("overflow", "visible", "important");
          }}
          for (var bi = 0; bi < boxes.length; bi++) {{
            var bx = boxes[bi];
            if (bx.closest && bx.closest(".sign-table")) continue;
            var useFont = isP2Page ? 9.4 : fontPx;
            var useLh = isP2Page ? 1.28 : lineHeight;
            bx.style.setProperty("font-size", useFont.toFixed(2) + "px", "important");
            bx.style.setProperty("line-height", String(useLh), "important");
            bx.style.setProperty("height", "auto", "important");
            bx.style.setProperty("max-height", "none", "important");
            bx.style.setProperty("overflow", "hidden", "important");
            bx.style.setProperty("flex-shrink", "0", "important");
            if (isP2Page) {{
              bx.style.setProperty("padding", "4px 8px", "important");
              bx.style.setProperty("margin-bottom", "1px", "important");
            }}
          }}
          for (var b = 0; b < badges.length; b++) {{
            if (isP2Page) {{
              badges[b].style.setProperty("font-size", "11px", "important");
              badges[b].style.setProperty("margin", "2px auto 1px auto", "important");
              badges[b].style.setProperty("padding", "2px 12px", "important");
            }} else {{
              badges[b].style.setProperty("font-size", Math.max(11.5, fontPx).toFixed(2) + "px", "important");
            }}
          }}
        }}
        var fontPx = isP2Page ? 9.4 : initialBase;
        applyBalanceFont(fontPx);
        if (page.scrollHeight > maxH + 0.5) {{
          while (fontPx > minFont + 0.001) {{
            fontPx = Math.max(minFont, +(fontPx - step).toFixed(2));
            applyBalanceFont(fontPx);
            if (page.scrollHeight <= maxH + 0.5) break;
            if (fontPx <= minFont + 0.001) break;
          }}
        }}
        page.style.setProperty("height", "295mm", "important");
        page.style.setProperty("min-height", "295mm", "important");
        page.style.setProperty("max-height", "295mm", "important");
        if (footer) footer.style.setProperty("margin-top", "auto", "important");
      }}
      numberA4Sheets();
      fitReportFrame();
    }}
    function autoFitReportPages() {{ autoBalanceReportPages(); }}
    function _clearPrintMinHeights() {{
      var pages = _a4CollectSheets();
      for (var i = 0; i < pages.length; i++) {{
        pages[i].style.setProperty("width", "210mm", "important");
        pages[i].style.setProperty("height", "295mm", "important");
        pages[i].style.setProperty("max-height", "295mm", "important");
        pages[i].style.setProperty("min-height", "295mm", "important");
        pages[i].style.setProperty("margin", "0", "important");
        pages[i].style.setProperty("padding", "7mm 11mm 6mm 11mm", "important");
        pages[i].style.setProperty("overflow", "hidden", "important");
        pages[i].style.setProperty("display", "flex", "important");
        pages[i].style.setProperty("flex-direction", "column", "important");
        pages[i].style.setProperty("justify-content", "space-between", "important");
      }}
      numberA4Sheets();
    }}
    function _scheduleAutoBalance() {{
      autoBalanceReportPages();
      setTimeout(autoBalanceReportPages, 60);
      setTimeout(autoBalanceReportPages, 250);
      setTimeout(function() {{ numberA4Sheets(); fitReportFrame(); }}, 320);
    }}
    document.addEventListener("DOMContentLoaded", _scheduleAutoBalance);
    window.addEventListener("load", _scheduleAutoBalance);
    window.addEventListener("beforeprint", function() {{
      autoBalanceReportPages();
      _clearPrintMinHeights();
    }});
    window.addEventListener("resize", function() {{
      autoBalanceReportPages();
      fitReportFrame();
    }});
    if (document.fonts && document.fonts.ready) {{
      document.fonts.ready.then(function() {{ _scheduleAutoBalance(); }}).catch(function() {{}});
    }}
    document.addEventListener("load", function() {{ autoBalanceReportPages(); fitReportFrame(); }}, true);
    setTimeout(_scheduleAutoBalance, 40);
    setTimeout(_scheduleAutoBalance, 400);
    </script>
    </head>
    <body class="{body_class}">
        <div class="report-viewport">
        <div class="report-sheet">
        <div class="{p1_page_class}">
            {build_header()}
            <div class="page-1-content a4-sheet-body">
                <div class="p1-section-group">
                    <div class="section-badge">تقرير حادث مروري</div>
                    <div class="section-badge badge-sub">معلومات الحادث</div>
                    <div class="table-scroll"><table class="accident-info-table">
                        <colgroup>
                            <col style="width:12%"><col style="width:10.5%"><col style="width:8.5%"><col style="width:14%">
                            <col style="width:8.5%"><col style="width:10%"><col style="width:9.5%"><col style="width:9.5%"><col style="width:17.5%">
                        </colgroup>
                        <tr>
                            <th>رقم الحادث</th><th>تاريخ الحادث</th><th>الوقت</th><th>موقع الحادث</th>
                            <th>نوع الحادث</th><th>عدد الإصابات</th><th>عدد الوفيات</th><th>الطقس</th><th>سبب الحادث</th>
                        </tr>
                        <tr>
                            <td>{acc_num}</td><td>{acc_date}</td><td>{acc_time}</td><td>{acc_loc}</td>
                            <td>{acc_type}</td><td>{acc_injuries}</td><td>{acc_deaths}</td><td>{acc_weather}</td><td>{acc_cause}</td>
                        </tr>
                    </table></div>
                </div>
                <div class="p1-section-group">
                    <div class="section-badge badge-sub">معلومات أطراف الحادث</div>
                    <div class="table-scroll"><table>
                        <tr>{parties_head}</tr>
                        {parties_rows}
                    </table></div>
                    {drivers_license_summary_html}
                </div>
                {"" if _split_vehicles_page else (f'''<div class="p1-section-group">
                    <div class="section-badge badge-sub">معلومات المركبات</div>
                    <div class="table-scroll"><table>
                        <tr>{vehicles_head}</tr>
                        {vehicles_rows}
                    </table></div>
                </div>''' if vehicles_rows.strip() else "")}
            </div>
            {official_footer_html}
        </div>
        {(f'''
        <div class="a4-sheet page report-page page-flow page-p1-vehicles">
            {build_header()}
            <div class="a4-sheet-body p1-body-flex">
                <div class="p1-section-group">
                    <div class="section-badge">معلومات المركبات</div>
                    <div class="table-scroll"><table>
                        <tr>{vehicles_head}</tr>
                        {vehicles_rows}
                    </table></div>
                </div>
            </div>
            {official_footer_html}
        </div>
        ''' if _split_vehicles_page else "")}
        <div class="a4-sheet page report-page page-flow page-p2">
            {build_header()}
            <div class="page-body page-body-flex autofit-page-body a4-sheet-body">
            <div class="p2-section">
            <div class="section-badge">نتائج الحادث</div>
            <div class="box-content autofit-box section-box content-box report-box results-box" data-autofit="results">{results_html}</div>
            </div>
            <div class="p2-section">
            <div class="section-badge">كيفية وقوع الحادث</div>
            <div class="box-content autofit-box section-box content-box report-box how-happened-box" data-autofit="how">{acc_how_html}</div>
            </div>
            {liability_html}
            </div>
            {official_footer_html}
        </div>
            <div class="a4-sheet page report-page page-three page-flow page-p3">
            {build_header()}
            <div class="p3-body-flex page-body page-body-flex a4-sheet-body">
                <div class="table-scroll"><table>
                    <tr><th>طبيعة وتصنيف الحادث</th></tr>
                    <tr><td>{html.escape(accident_nature_val or "")}</td></tr>
                </table></div>
                <div class="table-scroll"><table>
                    <tr><th>الحقوق الخاصة والعامة</th></tr>
                    <tr><td class="autofit-box" data-autofit="rights">{html.escape(rights_status_val or "")}</td></tr>
                </table></div>
                <div class="table-scroll"><table class="actions-table">
                    <tr><th class="actions-title">الإجراءات المتخذة</th></tr>
                    <tr><td class="actions-body autofit-box" data-autofit="actions">{final_actions_html}</td></tr>
                </table></div>
                {criminal_details_html}
                {sign_block_html}
            </div>
            {official_footer_html}
        </div>
        {sketch_page_html}
        {photos_pages_html}
        </div>
        </div>
    </body>
    </html>
    """
    try:
        full_report_html = _bayyinah_a4.inject_into_report_html(full_report_html)
    except Exception:
        pass
    # بعد محقّن A4: عرض أعمدة التوقيع بالتساوي حسب عدد المعدّين المفعّلين
    sign_half_assets = """
<style id="BAYYINAH_SIGN_HALF">
table.sign-table { width: 100% !important; }
</style>
<script>
(function(){
  function equalSignCols(){
    document.querySelectorAll("table.sign-table").forEach(function(table){
      var cols = table.querySelectorAll("col");
      var count = cols.length;
      if (!count) {
        var firstRow = table.querySelector("tbody tr");
        count = firstRow ? firstRow.querySelectorAll("td").length : 0;
      }
      if (!count) return;
      var width = (100 / count) + "%";
      cols.forEach(function(col){
        col.style.setProperty("width", width, "important");
      });
      table.querySelectorAll("th, td").forEach(function(cell){
        if (!cell.hasAttribute("colspan")) {
          cell.style.setProperty("width", width, "important");
        }
      });
    });
  }
  [60, 220, 520, 980, 1680, 2300].forEach(function(ms){ setTimeout(equalSignCols, ms); });
  window.addEventListener("load", equalSignCols);
  window.addEventListener("beforeprint", equalSignCols);
})();
</script>
"""
    if re.search(r"</body\s*>", full_report_html, flags=re.I):
        full_report_html = re.sub(
            r"(</body\s*>)",
            sign_half_assets + r"\1",
            full_report_html,
            count=1,
            flags=re.I,
        )
    else:
        full_report_html = full_report_html + sign_half_assets
    # تجاوز قواعد fitter اللاحقة على الصفحة الأولى فقط: توزيع space-evenly داخل 295mm
    _page1_layout_assets = """<!-- PAGE1_LAYOUT_OVERRIDE -->
<style id="PAGE1_LAYOUT_OVERRIDE_STYLE">
.page.report-page.page-p1, .a4-sheet.page-p1 {
  height: 295mm !important;
  min-height: 295mm !important;
  max-height: 295mm !important;
  overflow: hidden !important;
  padding: 7mm 11mm 6mm 11mm !important;
  display: flex !important;
  flex-direction: column !important;
  justify-content: space-between !important;
  box-sizing: border-box !important;
}
.page.report-page.page-p1 .page-1-content {
  flex: 1 1 auto !important;
  min-height: 0 !important;
  height: auto !important;
  max-height: none !important;
  display: flex !important;
  flex-direction: column !important;
  justify-content: space-evenly !important;
  gap: 0 !important;
  overflow: hidden !important;
}
.page.report-page.page-p1.p1-expand-tight .page-1-content {
  justify-content: flex-start !important;
  gap: 2mm !important;
}
.page.report-page.page-p1.p1-expand-comfort table:not(.sign-table) th,
.page.report-page.page-p1.p1-expand-comfort table:not(.sign-table) td {
  padding: 14px 8px !important;
  line-height: 1.75 !important;
  font-size: 13.75px !important;
}
.page.report-page.page-p1.p1-expand-comfort .section-badge {
  padding: 7px 24px !important;
  margin-bottom: 10px !important;
  font-size: 13px !important;
}
.page.report-page.page-p1.p1-expand-mid table:not(.sign-table) th,
.page.report-page.page-p1.p1-expand-mid table:not(.sign-table) td {
  padding: 9px 6px !important;
  line-height: 1.5 !important;
  font-size: 12.5px !important;
}
.page.report-page.page-p1.p1-expand-tight table:not(.sign-table) th,
.page.report-page.page-p1.p1-expand-tight table:not(.sign-table) td {
  padding: 5px 5px !important;
  line-height: 1.35 !important;
  font-size: 11px !important;
}
@media print {
  .page.report-page.page-p1, .a4-sheet.page-p1 {
    height: 295mm !important;
    min-height: 295mm !important;
    max-height: 295mm !important;
    overflow: hidden !important;
    padding: 7mm 11mm 6mm 11mm !important;
  }
  .page.report-page.page-p1 .page-1-content {
    justify-content: space-evenly !important;
  }
  .page.report-page.page-p1.p1-expand-tight .page-1-content {
    justify-content: flex-start !important;
  }
  .page.report-page.page-p1.p1-expand-comfort table:not(.sign-table) th,
  .page.report-page.page-p1.p1-expand-comfort table:not(.sign-table) td {
    padding: 14px 8px !important;
    line-height: 1.75 !important;
    font-size: 13.75px !important;
  }
  .page.report-page.page-p1.p1-expand-mid table:not(.sign-table) th,
  .page.report-page.page-p1.p1-expand-mid table:not(.sign-table) td {
    padding: 9px 6px !important;
    line-height: 1.5 !important;
  }
  .page.report-page.page-p1.p1-expand-tight table:not(.sign-table) th,
  .page.report-page.page-p1.p1-expand-tight table:not(.sign-table) td {
    padding: 5px 5px !important;
  }
}
</style>
<script>
(function(){
  function applyPage1Density(page, body, level){
    var pad = level === "tight" ? "5px 5px" : (level === "mid" ? "9px 6px" : "14px 8px");
    var lh = level === "tight" ? "1.35" : (level === "mid" ? "1.5" : "1.75");
    var font = level === "tight" ? "11px" : (level === "mid" ? "12.5px" : "13.75px");
    var badgePad = level === "tight" ? "3px 14px" : (level === "mid" ? "5px 18px" : "7px 24px");
    var badgeMb = level === "tight" ? "4px" : (level === "mid" ? "6px" : "10px");
    var cells = body.querySelectorAll("table:not(.sign-table) th, table:not(.sign-table) td");
    for (var c = 0; c < cells.length; c++) {
      cells[c].style.setProperty("padding", pad, "important");
      cells[c].style.setProperty("line-height", lh, "important");
      cells[c].style.setProperty("font-size", font, "important");
    }
    var badges = body.querySelectorAll(".section-badge");
    for (var b = 0; b < badges.length; b++) {
      badges[b].style.setProperty("padding", badgePad, "important");
      badges[b].style.setProperty("margin-bottom", badgeMb, "important");
    }
    var keepStart = page.classList.contains("p1-expand-tight");
    body.style.setProperty("justify-content", keepStart ? "flex-start" : "space-evenly", "important");
  }
  function lockPage1(){
    var pages = document.querySelectorAll(".page-p1");
    for (var i = 0; i < pages.length; i++) {
      var page = pages[i];
      page.style.setProperty("height", "295mm", "important");
      page.style.setProperty("min-height", "295mm", "important");
      page.style.setProperty("max-height", "295mm", "important");
      page.style.setProperty("overflow", "hidden", "important");
      page.style.setProperty("padding", "7mm 11mm 6mm 11mm", "important");
      page.style.setProperty("display", "flex", "important");
      page.style.setProperty("flex-direction", "column", "important");
      page.style.setProperty("justify-content", "space-between", "important");
      var body = page.querySelector(".page-1-content");
      if (!body) continue;
      body.style.setProperty("flex", "1 1 auto", "important");
      body.style.setProperty("display", "flex", "important");
      body.style.setProperty("flex-direction", "column", "important");
      body.style.setProperty("min-height", "0", "important");
      body.style.setProperty("overflow", "hidden", "important");
      var level = page.classList.contains("p1-expand-tight") ? "tight" : (page.classList.contains("p1-expand-mid") ? "mid" : "comfort");
      applyPage1Density(page, body, level);
      if (level === "comfort" && body.scrollHeight > body.clientHeight + 1) {
        level = "mid";
        applyPage1Density(page, body, level);
      }
      if ((level === "mid" || level === "comfort") && body.scrollHeight > body.clientHeight + 1) {
        applyPage1Density(page, body, "tight");
      }
    }
  }
  [60, 220, 500, 1000, 1800].forEach(function(ms){ setTimeout(lockPage1, ms); });
  window.addEventListener("load", lockPage1);
  window.addEventListener("beforeprint", lockPage1);
  window.addEventListener("resize", lockPage1);
  if (window.matchMedia) {
    var mq = window.matchMedia("print");
    if (mq.addEventListener) mq.addEventListener("change", lockPage1);
    else if (mq.addListener) mq.addListener(lockPage1);
  }
  window.__lockPage1Layout = lockPage1;
})();
</script>
"""
    _accident_info_table_assets = """<!-- ACCIDENT_INFO_TABLE_STYLE -->
<style id="ACCIDENT_INFO_TABLE_STYLE">
table.accident-info-table {
  width: 100% !important;
  max-width: 100% !important;
  table-layout: fixed !important;
}
table.accident-info-table th,
table.accident-info-table td,
.page-p1 table.accident-info-table th,
.page-p1 table.accident-info-table td,
.page.report-page.page-p1 table.accident-info-table th,
.page.report-page.page-p1 table.accident-info-table td,
.page.report-page.page-p1.p1-expand-comfort table.accident-info-table th,
.page.report-page.page-p1.p1-expand-comfort table.accident-info-table td,
.page.report-page.page-p1.p1-expand-mid table.accident-info-table th,
.page.report-page.page-p1.p1-expand-mid table.accident-info-table td,
.page.report-page.page-p1.p1-expand-tight table.accident-info-table th,
.page.report-page.page-p1.p1-expand-tight table.accident-info-table td {
  word-break: normal !important;
  overflow-wrap: normal !important;
  padding-left: 3px !important;
  padding-right: 3px !important;
  text-align: center !important;
  vertical-align: middle !important;
  box-sizing: border-box !important;
}
table.accident-info-table th,
.page-p1 table.accident-info-table th,
.page.report-page.page-p1 table.accident-info-table th {
  white-space: normal !important;
}
table.accident-info-table th:nth-child(1),
table.accident-info-table td:nth-child(1) { width: 12% !important; }
table.accident-info-table td:nth-child(1) { white-space: nowrap !important; }
table.accident-info-table th:nth-child(2),
table.accident-info-table td:nth-child(2) { width: 10.5% !important; }
table.accident-info-table td:nth-child(2) { white-space: nowrap !important; }
table.accident-info-table th:nth-child(3),
table.accident-info-table td:nth-child(3) { width: 8.5% !important; }
table.accident-info-table td:nth-child(3) { white-space: nowrap !important; }
table.accident-info-table th:nth-child(4),
table.accident-info-table td:nth-child(4) { width: 14% !important; }
table.accident-info-table th:nth-child(5),
table.accident-info-table td:nth-child(5) { width: 8.5% !important; }
table.accident-info-table th:nth-child(6),
table.accident-info-table td:nth-child(6) { width: 10% !important; }
table.accident-info-table th:nth-child(7),
table.accident-info-table td:nth-child(7) { width: 9.5% !important; }
table.accident-info-table th:nth-child(8),
table.accident-info-table td:nth-child(8) { width: 9.5% !important; }
table.accident-info-table th:nth-child(9),
table.accident-info-table td:nth-child(9) { width: 17.5% !important; }
</style>
<script>
(function(){
  function fixAccidentInfoTable(){
    document.querySelectorAll("table.accident-info-table").forEach(function(table){
      table.style.setProperty("width", "100%", "important");
      table.style.setProperty("table-layout", "fixed", "important");
      var cells = table.querySelectorAll("th, td");
      for (var i = 0; i < cells.length; i++) {
        var cell = cells[i];
        cell.style.setProperty("padding-left", "3px", "important");
        cell.style.setProperty("padding-right", "3px", "important");
        cell.style.setProperty("text-align", "center", "important");
        cell.style.setProperty("vertical-align", "middle", "important");
        cell.style.setProperty("box-sizing", "border-box", "important");
        cell.style.setProperty("word-break", "normal", "important");
        cell.style.setProperty("overflow-wrap", "normal", "important");
        if (cell.tagName === "TH") {
          cell.style.setProperty("white-space", "normal", "important");
        } else if (cell.cellIndex === 0 || cell.cellIndex === 1 || cell.cellIndex === 2) {
          cell.style.setProperty("white-space", "nowrap", "important");
        }
      }
    });
  }
  [80, 240, 520, 1020, 1820].forEach(function(ms){ setTimeout(fixAccidentInfoTable, ms); });
  window.addEventListener("load", fixAccidentInfoTable);
  window.addEventListener("beforeprint", fixAccidentInfoTable);
})();
</script>
"""
    if "</body>" in full_report_html:
        full_report_html = full_report_html.replace("</body>", _page1_layout_assets + _accident_info_table_assets + "</body>", 1)
    else:
        full_report_html += _page1_layout_assets + _accident_info_table_assets
    st.session_state["_cached_full_report_html"] = full_report_html
    return full_report_html

_on_print_tab = st.session_state.active_tab == MAIN_TAB_OPTIONS[3]
_print_now = bool(st.session_state.pop("_araq_build_print_html", False))
full_report_html = build_full_a4_report_html() if (_on_print_tab or _print_now) else ""
if _on_print_tab:
    _sketch_availability_control("include_sketch_choice_tab5", _on_sketch_choice_tab5)
    _adopted_sketch_now = str(st.session_state.get("sketch_data_url") or "").strip()
    if not _adopted_sketch_now.startswith("data:image/"):
        try:
            _load_remembered_sketch()
            _adopted_sketch_now = str(st.session_state.get("sketch_data_url") or "").strip()
        except Exception:
            pass
    if not _adopted_sketch_now.startswith("data:image/"):
        st.warning(
            "لا يوجد كروكي معتمد محفوظ. اعتمد الرسم من استوديو الكروكي قبل الطباعة حتى يظهر في ورقة A4.",
            icon="⚠️",
        )
    render_direct_print_button(
        full_report_html,
        label="🖨️ طباعة التقرير بصيغة A4 / حفظ كـ PDF",
        btn_id="tab4",
    )
    st.subheader("📄 معاينة حية للتقرير قبل الطباعة")
    st.components.v1.html(full_report_html, height=1200, scrolling=True)
with header_slot:
    render_compact_command_header(
        on_save_callback=_quick_save_from_header,
        on_reset_callback=_reset_new_accident,
        report_html=full_report_html,
        auto_print=_print_now,
    )
    _save_banner = st.session_state.pop("_save_success_banner", None)
    if _save_banner:
        st.success(f"تم الحفظ بنجاح — آخر حفظ: {_save_banner}")
    render_bayyinah_archive_panel()

# --- MultiSelect كحلي مطفي بأعلى أولوية (واجهة فقط — لا يمس A4) ---
st.markdown("""<style id="final-matte-multiselect-navy">
@media screen {
  /* إخفاء خيار Select all في قائمة MultiSelect */
  [data-baseweb="popover"] li[role="option"][aria-label*="Select all" i],
  [data-baseweb="popover"] li[role="option"][aria-label*="select all" i],
  [data-baseweb="popover"] li[role="option"][aria-label*="اختيار الكل"],
  [data-baseweb="popover"] li[role="option"][aria-label*="تحديد الكل"],
  [data-baseweb="menu"] li[role="option"][aria-label*="Select all" i],
  [data-baseweb="menu"] li[role="option"][aria-label*="اختيار الكل"] {
    display: none !important;
    height: 0 !important;
    max-height: 0 !important;
    overflow: hidden !important;
    padding: 0 !important;
    margin: 0 !important;
    border: none !important;
    visibility: hidden !important;
  }

  div[data-testid="stMultiSelect"] div[data-baseweb="select"] > div,
  [data-testid="stMultiSelect"] [data-baseweb="select"] > div {
    background: #0a1929 !important;
    background-color: #0a1929 !important;
    background-image: none !important;
    border: 1px solid #1e4976 !important;
    box-shadow: none !important;
    border-radius: 10px !important;
  }
  div[data-testid="stMultiSelect"] span[data-baseweb="tag"],
  div[data-testid="stMultiSelect"] [data-baseweb="tag"],
  [data-testid="stMultiSelect"] span[data-baseweb="tag"],
  [data-baseweb="tag"] {
    background: #102a43 !important;
    background-color: #102a43 !important;
    background-image: none !important;
    border: 1px solid #3b82f6 !important;
    box-shadow: none !important;
    border-radius: 8px !important;
    padding: 6px 12px !important;
    margin: 4px 0 !important;
    height: auto !important;
    max-width: 100% !important;
    white-space: normal !important;
  }
  [data-baseweb="tag"] span,
  div[data-testid="stMultiSelect"] [data-baseweb="tag"] span {
    color: #f8fafc !important;
    -webkit-text-fill-color: #f8fafc !important;
    font-weight: 700 !important;
    font-size: 14.5px !important;
    line-height: 1.6 !important;
    white-space: normal !important;
    text-shadow: none !important;
  }
  [data-baseweb="tag"] svg,
  [data-baseweb="tag"] [role="presentation"],
  div[data-testid="stMultiSelect"] [data-baseweb="tag"] svg,
  div[data-testid="stMultiSelect"] [data-baseweb="tag"] [role="presentation"] {
    color: #93c5fd !important;
    fill: #93c5fd !important;
  }
  [data-baseweb="tag"]:hover svg,
  [data-baseweb="tag"] svg:hover,
  [data-baseweb="tag"] [role="presentation"]:hover,
  div[data-testid="stMultiSelect"] [data-baseweb="tag"]:hover svg {
    color: #f87171 !important;
    fill: #f87171 !important;
  }
  [data-baseweb="popover"] ul,
  [data-baseweb="popover"] li,
  [role="option"],
  li[role="option"] {
    background: #0a1929 !important;
    background-color: #0a1929 !important;
    color: #f8fafc !important;
    -webkit-text-fill-color: #f8fafc !important;
    box-shadow: none !important;
  }
  [data-baseweb="popover"] li:hover,
  [role="option"]:hover,
  [role="option"][aria-selected="true"],
  li[role="option"]:hover,
  li[role="option"][aria-selected="true"] {
    background: #163a5f !important;
    color: #f8fafc !important;
    -webkit-text-fill-color: #f8fafc !important;
  }
}
</style>""", unsafe_allow_html=True)

try:
    ensure_core_accident_fields_from_vault()
    sync_page1_to_vault(
        extra_keys=list(PAGE1_EXTRA_SYNC_KEYS),
        write_disk=False,
        allow_blank_overwrite=False,
    )
except Exception:
    pass
try:
    _capture_persisted_tab_fields()
except Exception:
    pass
# لا finalize_run / autosave — الحفظ فقط بزر 💾
notify_bayyinah_ready()

# واجهة الشاشة فقط: RTL وتنسيق فاتح. لا يمس @media print ولا @page ولا قوالب A4.
st.markdown(
    """
<style id="bayyinah-screen-ui-rtl">
@media screen {
  html, body, .stApp,
  [data-testid="stAppViewContainer"],
  [data-testid="stMain"],
  [data-testid="stHeader"] {
    direction: rtl !important;
    text-align: right !important;
    background: #f4f7fb !important;
    color: #0f172a !important;
  }
  [data-testid="stMainBlockContainer"],
  .main .block-container {
    background: transparent !important;
  }
  section[data-testid="stSidebar"] {
    direction: rtl !important;
    text-align: right !important;
    box-sizing: border-box !important;
    background: #ffffff !important;
    color: #0f172a !important;
    border-left: 1px solid #dbe3ee !important;
    padding: 14px 18px 22px 16px !important;
  }
  section[data-testid="stSidebar"] > div,
  section[data-testid="stSidebar"] [data-testid="stSidebarContent"],
  section[data-testid="stSidebar"] [data-testid="stVerticalBlock"] {
    box-sizing: border-box !important;
    padding-right: 4px !important;
    padding-left: 4px !important;
  }
  h1, h2, h3, h4, h5, h6,
  p, label, li, span,
  [data-testid="stMarkdownContainer"],
  [data-testid="stMarkdownContainer"] *,
  [data-testid="stWidgetLabel"],
  [data-testid="stWidgetLabel"] p,
  [data-testid="stCaptionContainer"],
  [data-testid="stCaptionContainer"] p,
  [data-testid="stHeading"] * {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
    text-align: right !important;
  }
  .st-key-bayyinah_login_card h1,
  .st-key-bayyinah_login_card p,
  .st-key-bayyinah_archive_panel h3,
  .st-key-bayyinah_archive_panel h5 {
    text-align: right !important;
  }
  .st-key-bayyinah_login_card h1,
  .st-key-bayyinah_login_card p {
    text-align: center !important;
  }
  input, textarea, select,
  [data-baseweb="input"] input,
  [data-baseweb="textarea"] textarea,
  [data-testid="stTextInput"] input,
  [data-testid="stTextArea"] textarea,
  [data-testid="stNumberInput"] input,
  [data-testid="stSelectbox"] div,
  [data-baseweb="select"] > div {
    direction: rtl !important;
    text-align: right !important;
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
    background: #ffffff !important;
    border-color: #dbe3ee !important;
  }
  [data-testid="stTextInput"] div[data-baseweb="input"],
  [data-testid="stNumberInput"] div[data-baseweb="input"],
  [data-testid="stSelectbox"] div[data-baseweb="select"] > div,
  [data-testid="stMultiSelect"] div[data-baseweb="select"] > div,
  div[data-baseweb="textarea"] {
    background: #ffffff !important;
    border: 1px solid #dbe3ee !important;
    color: #0f172a !important;
    box-shadow: none !important;
  }
  [data-baseweb="popover"],
  [data-baseweb="menu"],
  [data-baseweb="select"] ul,
  ul[role="listbox"] {
    direction: rtl !important;
    text-align: right !important;
    background: #ffffff !important;
    color: #0f172a !important;
  }
  [data-baseweb="popover"] li,
  [data-baseweb="menu"] li,
  ul[role="listbox"] li,
  [role="option"] {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
    background: #ffffff !important;
    text-align: right !important;
  }
  [data-testid="stAlert"],
  [data-testid="stAlert"] *,
  .stAlert, .stAlert * {
    direction: rtl !important;
    text-align: right !important;
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
  }
  [data-testid="stDataFrame"],
  [data-testid="stTable"],
  [data-testid="stDataEditor"] {
    direction: rtl !important;
    text-align: right !important;
    background: #ffffff !important;
    color: #0f172a !important;
  }
  .stTabs [data-baseweb="tab-list"],
  .stTabs [role="tablist"] {
    direction: rtl !important;
    gap: 8px !important;
    background: #ffffff !important;
    border: 1px solid #dbe3ee !important;
    border-radius: 12px !important;
    padding: 6px !important;
  }
  .stTabs [data-baseweb="tab"],
  .stTabs [role="tab"] {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
    background: #f4f7fb !important;
    border-radius: 10px !important;
    padding: 8px 14px !important;
    font-weight: 700 !important;
  }
  .stTabs [aria-selected="true"] {
    background: #155e95 !important;
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
  }
  .stTabs [aria-selected="true"] * {
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
  }
  [data-testid="stVerticalBlockBorderWrapper"],
  [data-testid="stForm"],
  .st-key-bayyinah_archive_panel,
  .st-key-glow-dept,
  .st-key-glow-officers,
  .glow-container {
    background: #ffffff !important;
    border: 1px solid #dbe3ee !important;
    border-radius: 14px !important;
    color: #0f172a !important;
  }
  .st-key-bayyinah_archive_panel {
    padding: 14px 16px 16px !important;
    margin: 8px 0 14px !important;
  }
  html body div#root button[kind="secondary"],
  html body div#root button[data-testid="stBaseButton-secondary"],
  html body div#root button[data-testid="stBaseButton-secondaryFormSubmit"] {
    background: #ffffff !important;
    background-color: #ffffff !important;
    background-image: none !important;
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
    border: 1px solid #dbe3ee !important;
    font-weight: 700 !important;
  }
  html body div#root button[kind="secondary"] *,
  html body div#root button[data-testid="stBaseButton-secondary"] *,
  html body div#root button[data-testid="stBaseButton-secondaryFormSubmit"] * {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
  }
  html body div#root button[kind="primary"],
  html body div#root button[data-testid="stBaseButton-primary"],
  html body div#root button[data-testid="stBaseButton-primaryFormSubmit"] {
    background: #155e95 !important;
    background-color: #155e95 !important;
    background-image: none !important;
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
    border: 1px solid #155e95 !important;
    font-weight: 800 !important;
  }
  html body div#root button[kind="primary"]:hover,
  html body div#root button[data-testid="stBaseButton-primary"]:hover,
  html body div#root button[data-testid="stBaseButton-primaryFormSubmit"]:hover {
    background: #0f4c81 !important;
    background-color: #0f4c81 !important;
    border-color: #0f4c81 !important;
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
  }
  html body div#root button[kind="primary"] *,
  html body div#root button[data-testid="stBaseButton-primary"] *,
  html body div#root button[data-testid="stBaseButton-primaryFormSubmit"] * {
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
  }
  .bayyinah-cmd-bar {
    background: #ffffff !important;
    background-image: none !important;
    border: 1px solid #dbe3ee !important;
    box-shadow: none !important;
    color: #0f172a !important;
  }
  .bayyinah-cmd-title,
  .bayyinah-cmd-title span,
  .bayyinah-cmd-bar span {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
  }
  .bayyinah-status-pill {
    color: #0f4c81 !important;
    -webkit-text-fill-color: #0f4c81 !important;
    background: #e8eef6 !important;
    border-color: #dbe3ee !important;
  }
  div[data-testid="stMultiSelect"] span[data-baseweb="tag"],
  div[data-testid="stMultiSelect"] [data-baseweb="tag"],
  [data-testid="stMultiSelect"] span[data-baseweb="tag"],
  span[data-baseweb="tag"] {
    background: #e8eef6 !important;
    background-color: #e8eef6 !important;
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
    border: 1px solid #dbe3ee !important;
  }
  div[data-testid="stMultiSelect"] span[data-baseweb="tag"] *,
  [data-testid="stMultiSelect"] span[data-baseweb="tag"] *,
  [data-baseweb="tag"] span {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
  }
  [data-testid="stSelectbox"] .react-aria-ComboBox > div,
  [data-testid="stSelectbox"] [data-baseweb="select"] > div,
  [data-testid="stSelectboxVirtualDropdown"],
  div[data-testid="stMultiSelect"] div[data-baseweb="select"] > div,
  [data-testid="stMultiSelect"] [data-baseweb="select"] > div,
  [data-testid="stMultiSelect"] .react-aria-ComboBox > div,
  [data-testid="stMultiSelectVirtualDropdown"],
  [data-testid="stNumberInputContainer"] {
    background: #ffffff !important;
    background-color: #ffffff !important;
    background-image: none !important;
    color: #0f172a !important;
    border: 1px solid #dbe3ee !important;
    box-shadow: none !important;
  }
  [data-testid="stSelectbox"] input,
  [data-testid="stMultiSelect"] input,
  [data-testid="stSelectbox"] .react-aria-ComboBox > div *,
  [data-testid="stMultiSelect"] [data-baseweb="select"] > div * {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
  }
  [data-baseweb="popover"] li:hover,
  [data-baseweb="popover"] li:hover *,
  [role="option"]:hover,
  [role="option"]:hover *,
  [role="option"][aria-selected="true"],
  [role="option"][aria-selected="true"] *,
  li[role="option"]:hover *,
  li[role="option"][aria-selected="true"] * {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
    background: #e8eef6 !important;
  }
  [data-testid="stRadioOption"],
  [data-testid="stRadio"] [role="radiogroup"] label,
  div[role="radiogroup"] label[data-baseweb="radio"] {
    background: #ffffff !important;
    background-image: none !important;
    border: 1px solid #dbe3ee !important;
    border-radius: 10px !important;
    color: #0f172a !important;
    box-shadow: none !important;
  }
  [data-testid="stRadio"] [role="radiogroup"] label *,
  [data-testid="stRadioOption"] *,
  div[role="radiogroup"] label[data-baseweb="radio"] *,
  div[role="radiogroup"] label[data-baseweb="radio"] p,
  div[role="radiogroup"] label[data-baseweb="radio"] span {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
  }
  [data-testid="stRadioOption"]:has(input:checked),
  [data-testid="stRadio"] label:has(input:checked),
  [data-testid="stRadio"] [aria-checked="true"],
  div[role="radiogroup"] label[data-baseweb="radio"]:has(input:checked) {
    background: #155e95 !important;
    background-image: none !important;
    border: 1px solid #155e95 !important;
    color: #ffffff !important;
    box-shadow: none !important;
  }
  [data-testid="stRadio"] label:has(input:checked) *,
  [data-testid="stRadioOption"]:has(input:checked) *,
  div[role="radiogroup"] label[data-baseweb="radio"]:has(input:checked) *,
  div[role="radiogroup"] label[data-baseweb="radio"]:has(input:checked) p,
  div[role="radiogroup"] label[data-baseweb="radio"]:has(input:checked) span {
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
  }
  [data-testid="stCheckbox"] label {
    background: #ffffff !important;
    background-image: none !important;
    border: 1px solid #dbe3ee !important;
    border-radius: 10px !important;
    color: #0f172a !important;
  }
  [data-testid="stCheckbox"] label * {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
  }
  [data-testid="stCheckbox"] label:has(input:checked),
  [data-testid="stCheckbox"] [aria-checked="true"] {
    background: #e8eef6 !important;
    border: 1px solid #155e95 !important;
    color: #0f172a !important;
  }
  [data-testid="stCheckbox"] label:has(input:checked) * {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
  }
  [data-testid="stFileUploaderDropzone"] {
    background: #ffffff !important;
    border: 1.5px dashed #dbe3ee !important;
    color: #0f172a !important;
  }
  [data-testid="stFileUploaderDropzone"] span,
  [data-testid="stFileUploaderDropzone"] small,
  [data-testid="stFileUploaderDropzone"] div {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
  }
}
</style>
    """,
    unsafe_allow_html=True,
)

# إصلاحات بصرية حية للشاشة فقط — لا تمس @media print ولا @page ولا قوالب A4.
st.markdown(
    """
<style id="bayyinah-live-visual-fixes">
@media screen {
  [data-testid="stIconMaterial"],
  [data-testid*="icon"],
  .material-symbols-rounded,
  span[translate="no"] {
    font-family: "Material Symbols Rounded" !important;
    font-weight: normal !important;
    letter-spacing: normal !important;
    direction: ltr !important;
    text-align: center !important;
  }
  h1, h2, h3,
  [data-testid="stHeading"],
  [data-testid="stHeading"] h1,
  [data-testid="stHeading"] h2,
  [data-testid="stHeading"] h3,
  [data-testid="stHeading"] span,
  section[data-testid="stSidebar"] h1,
  section[data-testid="stSidebar"] h2,
  section[data-testid="stSidebar"] h3,
  section[data-testid="stSidebar"] [data-testid="stHeading"] * {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
  }
  #bayanah-right-menu-toggle {
    background: #ffffff !important;
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
    border: 1px solid #0284c7 !important;
    min-height: 44px !important;
  }
  .bayyinah-cmd-bar {
    display: flex !important;
    flex-direction: column !important;
    align-items: stretch !important;
    justify-content: flex-start !important;
    gap: 6px !important;
    overflow: visible !important;
    max-width: 100% !important;
  }
  .bayyinah-cmd-title,
  .bayyinah-status-pill {
    overflow: visible !important;
    max-width: 100% !important;
    width: 100% !important;
  }
  .bayyinah-cmd-title span,
  .bayyinah-status-pill {
    white-space: normal !important;
    overflow-wrap: anywhere !important;
  }
  [data-testid="stRadio"] [role="radiogroup"],
  [data-testid="stRadioOption"] {
    direction: rtl !important;
  }
  [data-testid="stRadio"] [role="radiogroup"] {
    display: flex !important;
    flex-wrap: wrap !important;
    align-items: center !important;
    gap: 8px !important;
  }
  [data-testid="stRadioOption"],
  [data-testid="stRadio"] [role="radiogroup"] label,
  [data-testid="stCheckbox"] label {
    display: inline-flex !important;
    flex-direction: row !important;
    direction: rtl !important;
    align-items: center !important;
    justify-content: flex-start !important;
    gap: 8px !important;
    white-space: normal !important;
    overflow: visible !important;
    max-width: 100% !important;
  }
  [data-testid="stRadioOption"] p,
  [data-testid="stRadio"] label p,
  [data-testid="stCheckbox"] label p {
    overflow-wrap: anywhere !important;
    white-space: normal !important;
  }
  div[data-baseweb="select"] {
    direction: rtl !important;
  }
  div[data-baseweb="select"] > div {
    display: flex !important;
    flex-direction: row !important;
    align-items: center !important;
    direction: rtl !important;
  }
  [data-testid="stSelectbox"] button[aria-label="Open"],
  [data-testid="stSelectbox"] button[aria-label="فتح القائمة"],
  [data-testid="stSelectbox"] button[aria-label="Clear value"],
  [data-testid="stSelectbox"] button[aria-label="مسح القيمة"],
  [data-testid="stMultiSelect"] button[aria-label="Open"],
  [data-testid="stMultiSelect"] button[aria-label="فتح القائمة"],
  [data-testid="stMultiSelect"] button[aria-label="Clear all"],
  [data-testid="stMultiSelect"] button[aria-label="مسح الكل"],
  div[data-baseweb="select"] [data-baseweb="icon"],
  div[data-baseweb="select"] svg {
    order: 3 !important;
    margin-inline-start: 6px !important;
    margin-inline-end: 0 !important;
  }
  [data-testid="stMultiSelect"] span[role="group"] {
    display: flex !important;
    flex-direction: row !important;
    flex-wrap: wrap !important;
    direction: rtl !important;
    align-items: stretch !important;
    gap: 8px !important;
    width: 100% !important;
    max-width: 100% !important;
    height: auto !important;
    background: transparent !important;
    border: none !important;
    padding: 0 !important;
  }
  [data-testid="stMultiSelect"] span[data-tag],
  [data-baseweb="tag"] {
    background: #e0f2fe !important;
    background-color: #e0f2fe !important;
    border: 1px solid #0284c7 !important;
    color: #0c4a6e !important;
    -webkit-text-fill-color: #0c4a6e !important;
    display: inline-flex !important;
    flex-direction: row !important;
    direction: rtl !important;
    align-items: center !important;
    gap: 8px !important;
    padding-inline: 10px 8px !important;
    min-height: 32px !important;
    height: auto !important;
    width: auto !important;
    max-width: 100% !important;
    white-space: normal !important;
  }
  [data-testid="stMultiSelect"] span[data-tag] span[title] {
    white-space: normal !important;
    overflow: visible !important;
    text-overflow: unset !important;
    overflow-wrap: anywhere !important;
    max-width: 100% !important;
  }
  [data-testid="stMultiSelect"] span[data-tag] *,
  [data-baseweb="tag"] *,
  [data-baseweb="tag"] span {
    color: #0c4a6e !important;
    -webkit-text-fill-color: #0c4a6e !important;
    background: transparent !important;
  }
  [data-testid="stMultiSelect"] button[aria-label^="Remove"],
  [data-testid="stMultiSelect"] button[aria-label^="إزالة"],
  [data-baseweb="tag"] button,
  [data-baseweb="tag"] [role="presentation"] {
    min-width: 24px !important;
    min-height: 24px !important;
    width: 24px !important;
    height: 24px !important;
    margin-inline: 6px 0 !important;
    color: #0c4a6e !important;
    fill: #0c4a6e !important;
    flex: 0 0 auto !important;
  }
  [data-baseweb="popover"],
  [data-baseweb="menu"],
  [role="listbox"],
  ul[role="listbox"] {
    background: #ffffff !important;
    color: #0f172a !important;
    direction: rtl !important;
  }
  [role="option"][data-key="__select_all__"],
  [role="option"][aria-label*="Select all" i],
  [role="option"][aria-label*="select all" i],
  [data-testid="stMultiSelectVirtualDropdown"] [role="option"][aria-label*="Select all" i] {
    display: none !important;
    height: 0 !important;
    max-height: 0 !important;
    overflow: hidden !important;
    padding: 0 !important;
    margin: 0 !important;
    visibility: hidden !important;
  }
  [data-baseweb="popover"] li,
  [data-baseweb="menu"] li,
  [role="option"],
  li[role="option"],
  [role="option"] *,
  li[role="option"] * {
    background: #ffffff !important;
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
    text-align: right !important;
  }
  [data-baseweb="popover"] li:hover,
  [data-baseweb="popover"] li:hover *,
  [role="option"]:hover,
  [role="option"]:hover *,
  [role="option"][aria-selected="true"],
  [role="option"][aria-selected="true"] *,
  li[role="option"]:hover,
  li[role="option"][aria-selected="true"],
  li[role="option"][aria-selected="true"] * {
    background: #e0f2fe !important;
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
  }
  [data-testid="stHorizontalBlock"] {
    align-items: flex-end !important;
  }
  [data-testid="stHorizontalBlock"] button {
    min-height: 40px !important;
  }
  .bayyinah-action-row {
    flex-wrap: nowrap !important;
    align-items: flex-end !important;
    gap: 8px !important;
  }
  .bayyinah-action-row > div:last-child {
    width: 44px !important;
    min-width: 44px !important;
    max-width: 44px !important;
  }
  .bayyinah-action-row > div:last-child button {
    width: 44px !important;
    min-width: 44px !important;
    max-width: 44px !important;
  }
  .bayyinah-action-row > div:not(:last-child) {
    min-width: 0 !important;
    flex: 1 1 auto !important;
  }
  @media (max-width: 768px) {
    .bayyinah-action-row > div:has([data-testid="stSelectbox"]) {
      flex: 0 0 132px !important;
      min-width: 132px !important;
      max-width: 148px !important;
    }
  }
  [data-testid="stExpander"] summary,
  [data-testid="stExpander"] details summary {
    display: flex !important;
    flex-direction: row !important;
    direction: rtl !important;
    align-items: center !important;
    gap: 8px !important;
  }
  [data-testid="stExpander"] summary p,
  [data-testid="stExpander"] summary span:not([data-testid="stIconMaterial"]) {
    overflow-wrap: anywhere !important;
  }
  [data-testid="stFileUploaderDropzone"] button {
    min-height: 36px !important;
  }
  section[data-testid="stSidebar"] {
    padding: 52px 18px 22px 16px !important;
  }
  .st-key-officer_role_mubasher,
  .st-key-officer_role_supervisor,
  .st-key-officer_role_manager,
  .officer-role-card {
    background: #f8fbff !important;
    border: 1px solid #dbe3ee !important;
    border-right: 3.5px solid #0284c7 !important;
    color: #0f172a !important;
  }
  .officer-role-title,
  .st-key-officer_role_mubasher p,
  .st-key-officer_role_supervisor p,
  .st-key-officer_role_manager p,
  .st-key-officer_role_mubasher label,
  .st-key-officer_role_supervisor label,
  .st-key-officer_role_manager label,
  .st-key-officer_role_mubasher span,
  .st-key-officer_role_supervisor span,
  .st-key-officer_role_manager span {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
  }
  .officer-role-title {
    color: #0f4c81 !important;
    -webkit-text-fill-color: #0f4c81 !important;
  }
  [data-testid="stTextInput"] input,
  [data-testid="stSelectbox"] input,
  [data-testid="stMultiSelect"] input,
  [data-testid="stTextArea"] textarea,
  [data-testid="stNumberInput"] input {
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
  }
  #bayanah-top-shield {
    display: none;
  }
  @media (max-width: 991px) {
    #bayanah-top-shield {
      display: block !important;
      position: fixed !important;
      top: 0 !important;
      right: 0 !important;
      left: 0 !important;
      height: 54px !important;
      z-index: 9999998 !important;
      pointer-events: none !important;
      background: #f4f7fb !important;
    }
    [data-testid="stMain"] .block-container {
      padding-top: 3.6rem !important;
    }
  }
  @media (max-width: 768px) {
    .bayyinah-cmd-bar {
      flex-direction: column !important;
      align-items: stretch !important;
    }
    [data-testid="stRadio"] [role="radiogroup"] {
      gap: 6px !important;
    }
  }
  iframe[title="st.iframe"] {
    background: transparent !important;
    border-color: #dbe3ee !important;
    box-shadow: none !important;
  }
  input::placeholder,
  textarea::placeholder {
    color: #475569 !important;
    opacity: 1 !important;
    -webkit-text-fill-color: #475569 !important;
  }
  [data-testid="stDataFrame"],
  [data-testid="stDataEditor"],
  [data-testid="stTable"] {
    --gdg-text-dark: #0f172a;
    --gdg-text-medium: #1e293b;
    --gdg-text-light: #334155;
    --gdg-bg-cell: #ffffff;
    --gdg-bg-header: #f8fafc;
    --gdg-border-color: #dbe3ee;
    color: #0f172a !important;
  }
  .st-key-active_tab label p,
  [data-testid="stRadioOption"] p {
    pointer-events: none !important;
  }
  button:focus-visible,
  [data-testid="stBaseButton-primary"]:focus-visible,
  [data-testid="stBaseButton-secondary"]:focus-visible,
  input:focus-visible,
  textarea:focus-visible,
  [role="radio"]:focus-visible,
  [role="tab"]:focus-visible {
    outline: 3px solid rgba(21, 94, 149, 0.35) !important;
    outline-offset: 2px !important;
  }
  [data-testid="stTextInput"] [data-baseweb="input"],
  [data-testid="stNumberInput"] [data-baseweb="input"],
  [data-testid="stTextArea"] [data-baseweb="textarea"],
  [data-testid="stSelectbox"] [data-baseweb="select"] > div,
  [data-testid="stTextInputRootElement"],
  [data-testid="stTextAreaRootElement"],
  [data-testid="stNumberInputContainer"] {
    background: #ffffff !important;
    color: #0f172a !important;
    border: 1px solid #dbe3ee !important;
    box-shadow: none !important;
  }
  [data-testid="stTextInput"] input::placeholder,
  [data-testid="stTextArea"] textarea::placeholder,
  [data-testid="stNumberInput"] input::placeholder,
  [data-testid="stSelectbox"] input::placeholder,
  [data-testid="stMultiSelect"] input::placeholder,
  input::placeholder,
  textarea::placeholder {
    color: #475569 !important;
    -webkit-text-fill-color: #475569 !important;
    opacity: 1 !important;
  }
  [data-testid="stVerticalBlockBorderWrapper"],
  [data-testid="stExpander"],
  [data-testid="stDataFrame"],
  [data-testid="stDataEditor"] {
    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04) !important;
  }
  .st-key-bayyinah_login_card [data-testid="stTextInput"] button,
  [data-testid="stTextInput"] button[aria-label="Show password"],
  [data-testid="stTextInput"] button[aria-label="Hide password"],
  [data-testid="stTextInput"] button[aria-label="إظهار الرمز"],
  [data-testid="stTextInput"] button[aria-label="إخفاء الرمز"] {
    min-width: 44px !important;
    min-height: 44px !important;
    width: 44px !important;
    height: 44px !important;
  }
}
</style>
    """,
    unsafe_allow_html=True,
)

inject_bayyinah_screen_polish_v1()

# عناوين وبطاقات العرض على الشاشة فقط — لا تمس قالب A4.
st.markdown(
    """
<style id="bayyinah-screen-bolder-cards-headings">
@media screen {
  [data-testid="stMain"] [data-testid="stHeading"] h2,
  [data-testid="stMain"] [data-testid="stHeading"] h3,
  [data-testid="stMainBlockContainer"] [data-testid="stHeading"] h2,
  [data-testid="stMainBlockContainer"] [data-testid="stHeading"] h3,
  section[data-testid="stSidebar"] [data-testid="stHeading"] h1,
  section[data-testid="stSidebar"] [data-testid="stHeading"] h2,
  section[data-testid="stSidebar"] [data-testid="stHeading"] h3,
  section[data-testid="stSidebar"] h2,
  section[data-testid="stSidebar"] h3 {
    font-weight: 800 !important;
    color: #0f172a !important;
    -webkit-text-fill-color: #0f172a !important;
  }
  [data-testid="stMainBlockContainer"] [data-testid="stHeading"] :is(h2, h3) {
    border-right: 5px solid #155e95 !important;
    padding-right: 12px !important;
    margin-top: 8px !important;
  }
  @media screen and (max-width: 640px) {
    [data-testid="stMainBlockContainer"] [data-testid="stHeading"] :is(h2, h3) {
      font-size: 1.15rem !important;
      line-height: 1.4 !important;
    }
  }
  .st-key-glow-dept,
  .st-key-glow-officers,
  .st-key-glow-install-bayyinah,
  .st-key-bayyinah_archive_panel,
  .glow-container,
  section[data-testid="stSidebar"] .st-key-glow-dept,
  section[data-testid="stSidebar"] .st-key-glow-officers,
  section[data-testid="stSidebar"] .st-key-glow-install-bayyinah {
    background: #ffffff !important;
    border: 1.5px solid #dbe3ee !important;
    border-right: 5px solid #155e95 !important;
    border-radius: 14px !important;
    box-shadow: 0 3px 12px rgba(15, 23, 42, 0.05) !important;
    padding: 14px 16px !important;
  }
  .st-key-officer_role_mubasher,
  .st-key-officer_role_supervisor,
  .st-key-officer_role_manager,
  section[data-testid="stSidebar"] .st-key-officer_role_mubasher,
  section[data-testid="stSidebar"] .st-key-officer_role_supervisor,
  section[data-testid="stSidebar"] .st-key-officer_role_manager {
    background: #ffffff !important;
    border: 1.5px solid #dbe3ee !important;
    border-right: 4px solid #0284c7 !important;
    border-radius: 12px !important;
    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04) !important;
    padding: 10px 12px 8px !important;
  }
  .st-key-officer_role_mubasher .officer-role-card,
  .st-key-officer_role_supervisor .officer-role-card,
  .st-key-officer_role_manager .officer-role-card,
  .officer-role-card {
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    padding: 0 !important;
    margin: 0 0 6px 0 !important;
  }
  .officer-role-title {
    font-size: 1rem !important;
    font-weight: 800 !important;
    color: #0f4c81 !important;
    -webkit-text-fill-color: #0f4c81 !important;
  }
}
</style>
    """,
    unsafe_allow_html=True,
)

# مسافات ومحاذاة RTL على الشاشة فقط — لا تمس قالب A4.
st.markdown(
    """
<style id="bayyinah-screen-rtl-spacing">
@media screen {
  [data-testid="stMainBlockContainer"] [data-testid="stHeading"] {
    margin-bottom: 12px !important;
  }
  [data-testid="stMainBlockContainer"] [data-testid="stWidgetLabel"],
  [data-testid="stMainBlockContainer"] [data-testid="stWidgetLabel"] p,
  section[data-testid="stSidebar"] [data-testid="stWidgetLabel"],
  section[data-testid="stSidebar"] [data-testid="stWidgetLabel"] p,
  #hijri-lux-trigger {
    text-align: right !important;
    direction: rtl !important;
  }
  [data-testid="stTextInput"] input,
  [data-testid="stNumberInput"] input,
  [data-testid="stTextArea"] textarea,
  [data-testid="stSelectbox"] input {
    text-align: right !important;
    direction: rtl !important;
  }
  div[data-testid="stElementContainer"]:has(#hijri-lux-trigger):not(:has(button)):not(:has(input)) {
    margin-bottom: 6px !important;
    padding: 0 !important;
  }
  [data-testid="stVerticalBlock"]:has(#hijri-lux-trigger) [data-testid="stPopoverButton"],
  [data-testid="stVerticalBlock"]:has(#hijri-lux-trigger) [data-testid="stPopoverButton"] * {
    direction: rtl !important;
  }
  [data-testid="stVerticalBlock"]:has(#hijri-lux-trigger) [data-testid="stPopoverButton"] {
    width: 100% !important;
    justify-content: space-between !important;
    padding-inline: 12px 14px !important;
  }
  [data-testid="stVerticalBlock"]:has(#hijri-lux-trigger) [data-testid="stPopoverButton"] > div {
    width: 100% !important;
    justify-content: space-between !important;
  }
  [data-testid="stVerticalBlock"]:has(#hijri-lux-trigger) [data-testid="stPopoverButton"] > div > div:first-child,
  [data-testid="stVerticalBlock"]:has(#hijri-lux-trigger) [data-testid="stPopoverButton"] > div > div:first-child * {
    justify-content: flex-start !important;
    text-align: right !important;
  }
  [data-testid="stMarkdownContainer"]:has(.bayyinah-cmd-bar) {
    margin-bottom: 0 !important;
  }
  html body .bayyinah-cmd-bar {
    margin-bottom: 0 !important;
  }
  @media (min-width: 992px) {
    [data-testid="stHorizontalBlock"]:has(.bayyinah-cmd-bar) {
      align-items: center !important;
    }
  }
  @media (max-width: 991px) {
    [data-testid="stHorizontalBlock"]:has(.bayyinah-cmd-bar) {
      gap: 12px !important;
      row-gap: 12px !important;
    }
  }
}
</style>
    """,
    unsafe_allow_html=True,
)
