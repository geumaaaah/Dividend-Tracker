"""국내 배당주 기반 은퇴 현금흐름 플래너"""

from __future__ import annotations

import io
import html
import uuid
import zipfile
import xml.etree.ElementTree as ET
from datetime import date

import pandas as pd
import plotly.express as px
import requests
import streamlit as st
import yfinance as yf
from dividend_explorer import render_explorer


APP_TITLE = "배당주머니: 배당으로 채우는 나의 생활비"
DART_BASE = "https://opendart.fss.or.kr/api"
REPORT_CODE = "11011"  # 사업보고서
MAX_SELECTION = 10
WEIGHT_ROUNDING_TOLERANCE = 0.05
FIXED_COSTS_KEY = "monthly_fixed_costs"
CHART_COLORS = [
    "#C4EAFC", "#9ADBF7", "#76C8F2", "#55B5E8", "#369FD6",
    "#2088BF", "#1172A5", "#0B5E8C", "#084A70", "#063A59",
]
FIXED_COST_ICONS = {
    "📱 통신": "📱", "🏋️ 운동": "🏋️", "🚇 교통": "🚇", "🏠 주거": "🏠",
    "🍽️ 식비": "🍽️", "☕ 카페·간식": "☕️", "🎬 문화·여가": "🎬",
    "🐶 반려동물": "🐶", "💊 건강·의료": "💊", "📚 교육·자기계발": "📚",
    "✈️ 여행": "✈️", "🎁 가족·선물": "🎁", "✨ 기타": "✨",
}
LIFESTYLE_ITEMS = [
    ("🍵", "아메리카노", 3_000, "잔"),
    ("🍪", "두쫀쿠", 6_000, "개"),
    ("🍲", "국밥", 10_000, "그릇"),
    ("🍗", "치킨", 20_000, "마리"),
]
MAX_LIFESTYLE_ICONS = 8

st.set_page_config(page_title=APP_TITLE, page_icon="💰", layout="wide")
st.markdown(
    """
    <style>
    div[data-testid="stButton"] button[kind="primary"],
    div[data-testid="stFormSubmitButton"] button {
        background-color: #ef5350;
        border-color: #ef5350;
        color: #ffffff;
        font-size: 0.8rem !important;
        font-weight: 600 !important;
        height: 44px !important;
        min-height: 44px;
        line-height: 1.2;
        padding: 0.5rem 1rem !important;
        width: 100%;
    }
    div[data-testid="stButton"] button[kind="primary"] *,
    div[data-testid="stFormSubmitButton"] button * {
        color: #ffffff !important;
        font-size: 0.8rem !important;
        font-weight: 600 !important;
    }
    div[data-testid="stButton"] button[kind="primary"]:hover,
    div[data-testid="stFormSubmitButton"] button:hover {
        background-color: #e64a45;
        border-color: #e64a45;
        color: #ffffff;
    }
    section[data-testid="stSidebar"] div[data-testid="stButton"] button,
    div[data-testid="stSidebar"] div[data-testid="stButton"] button {
        box-sizing: border-box !important;
        height: 36px !important;
        min-height: 36px !important;
        font-size: 0.85rem !important;
        line-height: 1 !important;
        padding: 0 0.5rem !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


def format_won(value: float | int) -> str:
    return f"₩{value:,.0f}"


def add_fixed_cost(name: str, icon: str, amount: int, priority: int, quantity: int = 1) -> str | None:
    """Append a validated fixed-cost entry, rejecting duplicate names."""
    clean_name = name.strip()
    if not clean_name:
        return "항목 이름을 입력해 주세요."

    costs = st.session_state.setdefault(FIXED_COSTS_KEY, [])
    if any(item["name"].casefold() == clean_name.casefold() for item in costs):
        return f"'{clean_name}' 항목이 이미 등록되어 있어요."

    costs.append({
        "id": uuid.uuid4().hex,
        "name": clean_name,
        "icon": icon.strip() or "✨",
        "amount": max(0, int(amount)),
        "quantity": max(1, int(quantity)),
        "priority": max(1, int(priority)),
    })
    return None


def remove_fixed_cost(item_id: str) -> None:
    st.session_state[FIXED_COSTS_KEY] = [
        item for item in st.session_state.get(FIXED_COSTS_KEY, [])
        if item["id"] != item_id
    ]


def clear_fixed_costs() -> None:
    st.session_state[FIXED_COSTS_KEY] = []


def allocate_dividend_to_fixed_costs(monthly_dividend: float, costs: list[dict]) -> tuple[list[dict], float]:
    """Allocate monthly dividends in priority order and return rows plus remainder."""
    remaining = max(0.0, float(monthly_dividend))
    rows = []
    ordered_costs = sorted(costs, key=lambda item: item["priority"])
    for item in ordered_costs:
        amount = max(0, int(item["amount"]))
        covered = min(remaining, amount)
        remaining -= covered
        if covered >= amount:
            status = "전액 충당"
        elif covered > 0:
            status = "일부 충당"
        else:
            status = "미충당"
        rows.append({
            "아이콘": item["icon"],
            "항목": item["name"],
            "횟수": max(1, int(item.get("quantity", 1))),
            "우선순위": item["priority"],
            "월 고정비(원)": amount,
            "배당 충당액(원)": covered,
            "상태": status,
            "부족액(원)": max(0, amount - covered),
        })
    return rows, remaining


def render_fixed_cost_sidebar() -> None:
    """Render persistent fixed-cost input and management controls in the sidebar."""
    costs = st.session_state.setdefault(FIXED_COSTS_KEY, [])
    st.sidebar.divider()
    st.sidebar.subheader("나의 고정비 방어")
    st.sidebar.caption(
        "휴대폰 요금, 헬스비, 교통비처럼 매달 반복되는 지출을 등록해보세요. "
        "월 환산 배당금으로 어떤 생활비까지 충당할 수 있는지를 알려드립니다."
    )

    category = st.sidebar.selectbox(
        "아이콘 선택", list(FIXED_COST_ICONS), key="fixed_cost_category",
    )
    if category == "✨ 기타":
        icon = st.sidebar.text_input("원하는 이모지", value="✨", key="fixed_cost_custom_icon")
    else:
        icon = FIXED_COST_ICONS[category]

    name = st.sidebar.text_input("항목 이름", key="fixed_cost_name_input")
    quantity = st.sidebar.number_input(
        "횟수(번)", min_value=1, value=1, step=1, key="fixed_cost_quantity_input",
    )
    amount_text = st.sidebar.text_input(
        "1회당 월 금액(원)", value="0원", key="fixed_cost_amount_input",
        on_change=format_won_input, args=("fixed_cost_amount_input",),
    )
    priority = st.sidebar.number_input(
        "충당 우선순위", min_value=1,
        value=max(1, len(costs) + 1), step=1, key="fixed_cost_priority_input",
    )
    submitted = st.sidebar.button("항목 추가", key="add_fixed_cost_button")
    if submitted:
        amount = parse_won_input(amount_text)
        if amount is None:
            message = "월 금액을 0 이상의 정수로 입력해 주세요."
        else:
            message = add_fixed_cost(name, icon, amount * int(quantity), priority, int(quantity))
        if message:
            st.sidebar.warning(message)

    costs = st.session_state.get(FIXED_COSTS_KEY, [])
    if costs:
        st.sidebar.markdown("**등록된 고정비**")
        for item in sorted(costs, key=lambda entry: entry["priority"]):
            label_col, delete_col = st.sidebar.columns([3, 2], vertical_alignment="center")
            label_col.markdown(
                f"<div style='box-sizing:border-box;height:36px;margin:0;padding:0;display:flex;align-items:center;font-size:1rem;line-height:1.2;'>"
                f"{html.escape(item['icon'])}&nbsp;{html.escape(item['name'])}</div>",
                unsafe_allow_html=True,
            )
            delete_col.button(
                "삭제", key=f"delete_fixed_cost_{item['id']}",
                on_click=remove_fixed_cost, args=(item["id"],),
                use_container_width=True,
            )
        st.sidebar.button("전체 초기화", on_click=clear_fixed_costs, key="clear_fixed_costs")


def render_dividend_lifestyle(monthly_dividend: float) -> None:
    """Show monthly dividend as familiar everyday purchases."""
    st.subheader("배당 생활비 번역기")
    st.markdown(
        "<div style='color:#000000;font-size:1rem;line-height:1.5;'>"
        "사이드바의 <strong>나의 고정비 방어</strong>에 매달 반복되는 지출을 등록하면, "
        "배당금으로 얼마나 충당할 수 있는지 확인할 수 있어요.</div>",
        unsafe_allow_html=True,
    )
    for icon, name, price, unit in LIFESTYLE_ITEMS:
        count = max(0, int(monthly_dividend // price))
        shown_count = min(count, MAX_LIFESTYLE_ICONS)
        repeated_icons = "".join(
            f'<span style="display:inline-flex;align-items:center;justify-content:center;font-size:1.55rem;line-height:1;">{icon}</span>'
            for _ in range(shown_count)
        )
        safe_icon = html.escape(icon)
        quantity = f"약 {count:,}{unit}" if count <= MAX_LIFESTYLE_ICONS else f"×{count:,}{unit}"
        icon_display = repeated_icons or (
            f"<span style='font-size:.92rem;color:#000;'>아직 1{unit}을 충당하기 어려워요</span>"
        )
        st.markdown(
            f"""
            <div style="display:flex;align-items:center;gap:20px;width:100%;min-height:78px;margin:0 0 10px;
                        padding:12px 18px;box-sizing:border-box;border:1px solid #b9e5f7;border-radius:16px;
                        background:linear-gradient(145deg,#f3fbff,#e5f6ff);">
              <div style="flex:0 0 170px;font-size:1.05rem;font-weight:700;color:#000;">{safe_icon} {html.escape(name)}</div>
              <div style="display:flex;flex-wrap:nowrap;align-items:center;gap:12px;flex:1;min-width:0;padding:2px 0;">
                {icon_display}
                <span style="flex:0 0 auto;font-size:1.05rem;font-weight:700;color:#000;white-space:nowrap;">{quantity}</span>
              </div>
              <div style="flex:0 0 145px;text-align:right;white-space:nowrap;">
                <div style="color:#000;font-size:.88rem;">{price:,}원/{unit}</div>
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )


def render_fixed_cost_status(monthly_dividend: float) -> None:
    """Show how much of each registered monthly fixed cost is covered."""
    st.subheader("나의 고정비 방어 현황")
    costs = st.session_state.get(FIXED_COSTS_KEY, [])
    if not costs:
        st.info("사이드바에서 월 고정비를 등록하면 배당금으로 방어 가능한 생활비를 확인할 수 있어요.")
        return

    rows, remaining = allocate_dividend_to_fixed_costs(monthly_dividend, costs)
    for row in rows:
        quantity = row["횟수"]
        per_item = row["월 고정비(원)"] / quantity if quantity else row["월 고정비(원)"]
        covered_count = min(quantity, int(row["배당 충당액(원)"] // per_item)) if per_item > 0 else quantity
        if row["배당 충당액(원)"] >= row["월 고정비(원)"]:
            coverage_status = "방어완료!"
        elif row["배당 충당액(원)"] > 0:
            coverage_status = "일부 방어"
        else:
            coverage_status = "미방어"
        count_label = f"×{covered_count:,}/{quantity:,}번 {coverage_status}"
        covered = format_won(row["배당 충당액(원)"])
        total = format_won(row["월 고정비(원)"])
        st.markdown(
            f"""
            <div style="display:flex;align-items:center;gap:20px;width:100%;min-height:78px;margin:0 0 10px;
                        padding:12px 18px;box-sizing:border-box;border:1px solid #b9e5f7;border-radius:16px;
                        background:linear-gradient(145deg,#f3fbff,#e5f6ff);">
              <div style="flex:0 0 170px;font-size:1.05rem;font-weight:700;color:#000;">{html.escape(row['아이콘'])} {html.escape(row['항목'])}</div>
              <div style="display:flex;flex-wrap:nowrap;align-items:center;gap:12px;flex:1;min-width:0;padding:2px 0;">
                <span style="flex:0 0 auto;font-size:1.05rem;font-weight:700;color:#000;white-space:nowrap;">{count_label}</span>
              </div>
              <div style="flex:0 0 145px;text-align:right;white-space:nowrap;font-size:.88rem;color:#000;">
                {covered} / {total}
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    if remaining > 0:
        st.write(f"고정비를 모두 충당하고도 {format_won(remaining)}이 남아요.")


def parse_won_input(raw: str) -> int | None:
    """Parse a non-negative integer KRW field that may contain grouping commas."""
    digits = raw.strip().removesuffix("원").replace(",", "").strip()
    if not digits or not digits.isdecimal():
        return None
    return int(digits)


def format_won_input(key: str) -> None:
    """Normalize a committed text input to comma-separated KRW."""
    raw = st.session_state.get(key, "").strip().removesuffix("원").replace(",", "").strip()
    if raw.isdecimal():
        st.session_state[key] = f"{int(raw):,}원"


def get_dart_api_key() -> str:
    try:
        return str(st.secrets.get("DART_API_KEY", "")).strip()
    except Exception:
        return ""


@st.cache_data(ttl=24 * 60 * 60, show_spinner=False)
def load_listed_companies() -> pd.DataFrame:
    """Load KRX listings and match them to DART corp codes by stock code."""
    key = get_dart_api_key()
    if not key:
        raise RuntimeError("OpenDART API 키가 설정되지 않았습니다.")

    response = requests.get(
        f"{DART_BASE}/corpCode.xml", params={"crtfc_key": key}, timeout=30
    )
    response.raise_for_status()
    content = response.content
    if not zipfile.is_zipfile(io.BytesIO(content)):
        # OpenDART returns an XML error envelope (status/message) instead of a
        # ZIP when the key, quota, or request is rejected. Surface that detail.
        try:
            error_root = ET.fromstring(content)
            dart_status = error_root.findtext(".//status")
            dart_message = error_root.findtext(".//message")
        except ET.ParseError:
            dart_status = None
            dart_message = None
        if dart_status or dart_message:
            details = f" ({dart_status})" if dart_status else ""
            message = dart_message or "OpenDART가 상세 메시지를 반환하지 않았습니다."
            raise RuntimeError(f"OpenDART 기업코드 조회 오류{details}: {message}")
        content_type = response.headers.get("Content-Type", "알 수 없음")
        raise RuntimeError(
            "OpenDART 기업코드 응답이 ZIP 형식이 아닙니다. "
            f"응답 형식: {content_type}. API 키 또는 OpenDART 서비스 응답을 확인해 주세요."
        )
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        xml_name = next((name for name in archive.namelist() if name.lower().endswith(".xml")), None)
        if not xml_name:
            raise RuntimeError("기업코드 XML 파일을 찾을 수 없습니다.")
        root = ET.fromstring(archive.read(xml_name))

    dart_rows = []
    for item in root.findall(".//list"):
        corp_code = (item.findtext("corp_code") or "").strip()
        name = (item.findtext("corp_name") or "").strip()
        stock_code = (item.findtext("stock_code") or "").strip()
        if corp_code and name and stock_code:
            dart_rows.append({"corp_code": corp_code, "기업명": name, "종목코드": stock_code.zfill(6)})
    dart_df = pd.DataFrame(dart_rows)
    if dart_df.empty:
        raise RuntimeError("종목코드가 있는 OpenDART 기업을 찾지 못했습니다.")

    # OpenDART defines stock_code as a 6-digit issue code for listed companies.
    # Restrict the searchable universe to rows that have that code.
    dart_df["표시명"] = dart_df["기업명"] + " (" + dart_df["종목코드"] + ")"
    return dart_df.drop_duplicates(["corp_code", "종목코드"]).sort_values(["기업명", "종목코드"])


@st.cache_data(ttl=60 * 60, show_spinner=False)
def fetch_dividend(corp_code: str) -> dict:
    """Return common-share cash DPS from the latest completed business year's annual report."""
    key = get_dart_api_key()
    if not key:
        raise RuntimeError("OpenDART API 키가 설정되지 않았습니다.")
    year = date.today().year - 1
    response = requests.get(
        f"{DART_BASE}/alotMatter.json",
        params={"crtfc_key": key, "corp_code": corp_code, "bsns_year": str(year), "reprt_code": REPORT_CODE},
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("status") == "013":
        return {
            "dps": 0.0,
            "year": year,
            "status": "자료 없음 · DPS 0원 가정",
        }
    if payload.get("status") != "000":
        raise RuntimeError(payload.get("message", "배당 정보를 조회하지 못했습니다."))
    rows = payload.get("list", [])
    # Several DART rows contain "현금" (including cash dividend yield in %).
    # Select only the per-share cash dividend row, whose unit is KRW/share.
    candidates = [
        row for row in rows
        if "".join(str(row.get("stock_knd", "")).split()) == "보통주"
        and "".join(str(row.get("se", "")).split()) == "주당현금배당금(원)"
    ]
    for row in candidates:
        raw = str(row.get("thstrm", "")).replace(",", "").strip()
        try:
            dps = float(raw)
        except (TypeError, ValueError):
            continue
        if dps >= 0:
            label = "DPS 0원 공시" if dps == 0 else "보통주 현금 DPS 공시"
            return {"dps": dps, "year": year, "status": label}
    return {
        "dps": 0.0,
        "year": year,
        "status": "현금 DPS 항목 없음 · 0원 가정",
    }


@st.cache_data(ttl=15 * 60, show_spinner=False)
def fetch_latest_close(code: str) -> tuple[float | None, str | None]:
    """Get the latest available daily close from Yahoo Finance via yfinance."""
    failures = []
    for suffix in (".KS", ".KQ"):
        try:
            history = yf.Ticker(f"{code}{suffix}").history(
                period="1mo", interval="1d", auto_adjust=False,
                actions=False, raise_errors=True,
            )
            if history is None or history.empty or "Close" not in history.columns:
                continue
            closes = pd.to_numeric(history["Close"], errors="coerce").dropna()
            if not closes.empty:
                return float(closes.iloc[-1]), str(pd.Timestamp(closes.index[-1]).date())
        except Exception as exc:
            failures.append(str(exc))
    if failures:
        raise RuntimeError("Yahoo Finance에서 최근 종가를 가져오지 못했습니다.") from None
    return None, None


screen = st.sidebar.radio(
    "화면", ["배당생활 시뮬레이션", "배당 종목 탐색"], key="app_screen"
)
st.markdown(
    "<h3 style='margin:0 0 1.6rem;color:#30313d;font-size:1.75rem;font-weight:600;line-height:1.3;'>"
    "💰 배당주머니: 배당으로 채우는 나의 생활비</h3>",
    unsafe_allow_html=True,
)
render_fixed_cost_sidebar()
if screen == "배당 종목 탐색":
    explorer_api_key = get_dart_api_key()
    if not explorer_api_key:
        st.info("배당 종목 탐색에는 OpenDART API 키가 필요합니다. 설정 방법은 README.md를 확인해 주세요.")
        st.stop()
    try:
        with st.spinner("국내 상장기업 목록을 불러오는 중입니다…"):
            explorer_companies = load_listed_companies()
        render_explorer(explorer_companies, explorer_api_key)
    except Exception as exc:
        st.error(f"배당 종목 탐색 데이터를 불러오지 못했습니다: {exc}")
    st.divider()
    st.caption("참고용 정보입니다. 배당·주가는 변동하며 일부 자료는 비어 있을 수 있습니다. 투자 판단은 본인 책임입니다.")
    st.stop()

st.subheader("배당생활 시뮬레이션")
st.markdown(
    "투자 가능 자산과 희망 월 생활비를 입력해 배당 현금흐름을 확인해 보세요!  \n"
    "배당 종목을 먼저 살펴보고 싶다면 사이드바에서 **배당 종목 탐색**을 선택하세요."
)

input_cols = st.columns(2)
with input_cols[0]:
    assets_text = st.text_input(
        "투자 가능 자산", value="200,000,000원", key="assets_input",
        on_change=format_won_input, args=("assets_input",),
        help="원 단위 정수로 입력하세요. 천 단위 쉼표와 원 표시가 적용됩니다.",
    )
with input_cols[1]:
    monthly_expense_text = st.text_input(
        "희망 월 생활비", value="1,500,000원", key="monthly_expense_input",
        on_change=format_won_input, args=("monthly_expense_input",),
        help="원 단위 정수로 입력하세요. 천 단위 쉼표와 원 표시가 적용됩니다.",
    )
assets = parse_won_input(assets_text)
monthly_expense = parse_won_input(monthly_expense_text)

if assets is None or monthly_expense is None:
    st.warning("투자 가능 자산과 희망 월 생활비를 0 이상의 정수로 입력해 주세요.")
    st.stop()

api_key = get_dart_api_key()
if not api_key:
    st.info(
        "OpenDART API 키가 필요합니다. 프로젝트의 `.streamlit/secrets.toml` 파일에 "
        '`DART_API_KEY = "발급받은_키"`를 설정한 뒤 앱을 새로고침해 주세요. '
        "설정 방법은 README.md에 있습니다."
    )
    st.stop()

try:
    with st.spinner("국내 상장기업 목록을 불러오는 중입니다…"):
        companies = load_listed_companies()
except Exception as exc:
    st.error(f"기업 목록을 불러오지 못했습니다: {exc}")
    st.stop()

labels = companies["표시명"].tolist()
if "simulation_selection" not in st.session_state:
    saved_codes = st.session_state.get("portfolio_codes", [])
    st.session_state["simulation_selection"] = companies.loc[
        companies["종목코드"].isin(saved_codes), "표시명"
    ].tolist()
selection = st.multiselect(
    "투자할 기업 선택 (최대 10개)", labels,
    max_selections=MAX_SELECTION,
    key="simulation_selection",
    help="기업명을 입력해 검색할 수 있습니다. OpenDART 기업코드와 KRX 종목 목록에 모두 있는 종목만 표시합니다.",
)
selected_codes = companies.loc[companies["표시명"].isin(selection), "종목코드"].tolist()
st.session_state["portfolio_codes"] = selected_codes
previous_weight_codes = st.session_state.get("simulation_weight_codes")
if previous_weight_codes is not None and set(previous_weight_codes) != set(selected_codes):
    # A changed portfolio starts from equal weights; manual weights remain intact
    # while the selected companies stay the same.
    default_weight = round(100.0 / len(selected_codes), 2) if selected_codes else 0.0
    selected_companies = companies[companies["종목코드"].isin(selected_codes)]
    for _, company in selected_companies.iterrows():
        st.session_state[f"weight_{company['corp_code']}"] = default_weight
st.session_state["simulation_weight_codes"] = selected_codes

selected = companies[companies["표시명"].isin(selection)].copy()
weights: dict[str, float] = {}
if not selected.empty:
    st.subheader("종목별 투자 비중")
    cols = st.columns(min(len(selected), 3))
    default_weight = round(100.0 / len(selected), 2)
    for i, (_, company) in enumerate(selected.iterrows()):
        label = company["표시명"]
        with cols[i % len(cols)]:
            weights[company["종목코드"]] = st.number_input(
                f"{label} 비중(%)", min_value=0.0, max_value=100.0,
                value=default_weight, step=0.01, format="%.2f",
                key=f"weight_{company['corp_code']}",
            )

weight_total = sum(weights.values())
if selected.empty:
    pass
elif abs(weight_total - 100.0) > WEIGHT_ROUNDING_TOLERANCE:
    st.warning(
        f"투자 비중 합계가 {weight_total:.2f}%입니다. "
        f"합계를 100%에 가깝게 조정해 주세요. (허용 오차 ±{WEIGHT_ROUNDING_TOLERANCE:.2f}%p)"
    )
else:
    # Normalize the tiny rounding difference so the portfolio uses exactly the
    # available assets without changing the relative weights the user entered.
    weights = {code: weight * 100.0 / weight_total for code, weight in weights.items()}
    with st.spinner("최근 종가와 배당 정보를 조회하고 있습니다…"):
        analysis_rows = []
        errors = []
        for _, company in selected.iterrows():
            code = company["종목코드"]
            investment = assets * weights[code] / 100.0
            try:
                price, price_date = fetch_latest_close(code)
                dividend = fetch_dividend(company["corp_code"])
                if price is None or price <= 0:
                    errors.append(f"{company['기업명']} ({code}): 최근 종가를 가져오지 못했습니다.")
                    continue
                shares = int(investment // price)
                dps = float(dividend["dps"])
                analysis_rows.append({
                    "기업명": company["기업명"], "종목코드": code,
                    "투자 비중(%)": weights[code], "투자금(원)": investment,
                    "현재 주가(원)": price, "매수 가능 주식 수(주)": shares,
                    "주당 배당금(DPS, 원)": dps,
                    "배당수익률(%)": dps / price * 100,
                    "예상 연 배당금(원)": shares * dps,
                    "남는 현금(원)": investment - shares * price,
                    "배당 정보 상태": dividend["status"],
                    "배당 기준 사업연도": dividend["year"], "종가 기준일": price_date,
                })
            except Exception as exc:
                errors.append(f"{company['기업명']} ({code}): 데이터 조회 실패 ({exc})")

    if errors:
        st.warning("주가 또는 API 조회에 실패한 종목이 있어 포트폴리오 계산을 중단했습니다.")
        for error in errors:
            st.write(f"- {error}")
    elif analysis_rows:
        result = pd.DataFrame(analysis_rows)
        invested = float(result["투자금(원)"].sum())
        annual_dividend = float(result["예상 연 배당금(원)"].sum())
        monthly_dividend = annual_dividend / 12
        coverage = monthly_dividend / monthly_expense * 100 if monthly_expense > 0 else 0.0
        shortfall = monthly_expense - monthly_dividend
        portfolio_yield = annual_dividend / invested if invested > 0 else 0.0
        target_assets = monthly_expense * 12 / portfolio_yield if portfolio_yield > 0 else None

        st.subheader("핵심 결과")
        cards = st.columns(4)
        cards[0].metric("예상 연 배당금", format_won(annual_dividend))
        cards[1].metric("월 환산 예상 배당금", format_won(monthly_dividend))
        cards[2].metric("생활비 충당률", f"{coverage:.1f}%")
        cards[3].metric("월 부족액", format_won(max(0, shortfall)))
        st.caption(
            f"실제 투자금 {format_won(invested)} · 남는 현금 "
            f"{format_won(float(result['남는 현금(원)'].sum()))} · "
            f"포트폴리오 배당수익률 {portfolio_yield * 100:.2f}%  \n"
            "배당 정보 기준 사업연도 및 최근 종가 기준일: " + ", ".join(
                f"{r['기업명']} {r['배당 기준 사업연도']}년 / {r['종가 기준일']}"
                for _, r in result.iterrows()
            )
        )
        if st.session_state.get(FIXED_COSTS_KEY):
            render_fixed_cost_status(monthly_dividend)
        else:
            render_dividend_lifestyle(monthly_dividend)

        st.subheader("종목별 분석")
        display = result[[
            "기업명", "종목코드", "투자 비중(%)", "투자금(원)", "현재 주가(원)",
            "매수 가능 주식 수(주)", "주당 배당금(DPS, 원)", "배당수익률(%)",
            "예상 연 배당금(원)", "남는 현금(원)", "배당 정보 상태",
        ]].copy()
        st.dataframe(display, hide_index=True, use_container_width=True,
                     column_config={
                         "투자 비중(%)": st.column_config.NumberColumn(format="%.2f%%"),
                         "배당수익률(%)": st.column_config.NumberColumn(format="%.2f%%"),
                         **{c: st.column_config.NumberColumn(format="₩%,.0f") for c in [
                             "투자금(원)", "현재 주가(원)", "주당 배당금(DPS, 원)", "예상 연 배당금(원)", "남는 현금(원)"
                         ]},
                     })
        assumed_zero = result[result["배당 정보 상태"].str.contains("가정", na=False)]
        if not assumed_zero.empty:
            names = ", ".join(
                f"{row['기업명']} ({row['종목코드']})" for _, row in assumed_zero.iterrows()
            )
            st.warning(
                f"{names}: 최근 사업보고서에서 배당자료를 확인하지 못해 DPS 0원으로 계산했습니다. "
            )

        chart_cols = st.columns(2)
        with chart_cols[0]:
            pie_chart = px.pie(
                result, names="기업명", values="투자 비중(%)", hole=0.48,
                title="종목별 투자 비중",
                color_discrete_sequence=CHART_COLORS,
            )
            pie_chart.update_traces(texttemplate="<b>%{percent:.0%}</b>")
            st.plotly_chart(pie_chart, use_container_width=True)
        with chart_cols[1]:
            dividend_chart = px.bar(
                result, x="기업명", y="예상 연 배당금(원)",
                title="예상 연 배당금 기여도",
                color="기업명", color_discrete_sequence=CHART_COLORS,
            )
            dividend_chart.update_traces(
                texttemplate="<b>%{y:,.0f}원</b>", textposition="outside",
                textfont_color="#000000", cliponaxis=False,
            )
            dividend_chart.update_layout(showlegend=False)
            st.plotly_chart(dividend_chart, use_container_width=True)

        if target_assets is None:
            target_message = "포트폴리오 배당수익률이 0%이므로 목표 투자자산을 계산할 수 없습니다."
        else:
            target_message = (
                "현재 포트폴리오 수익률 기준, 희망 생활비를 충당하기 위한 "
                f"목표 투자자산은 약 <strong>{format_won(target_assets)}</strong>입니다."
            )
        st.markdown(
            f"""
            <div style="margin-top:18px;padding:18px 22px;border:1px solid #b9e5f7;border-radius:14px;
                        background:linear-gradient(145deg,#f3fbff,#e5f6ff);color:#345766;line-height:1.8;">
              <div>현재 포트폴리오는 희망 월 생활비의 약 <strong>{coverage:.1f}%</strong>를 배당으로 충당할 수 있습니다.</div>
              <div>{target_message}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
st.divider()
st.caption("데이터: OpenDART 배당·기업정보, Yahoo Finance 주가. 정수 주식 매수를 가정한 교육용 참고 자료이며 실제 배당과 수익은 달라질 수 있습니다.")
