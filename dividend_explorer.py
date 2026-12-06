"""Cached dividend discovery view for the Streamlit app."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import plotly.express as px
import requests
import streamlit as st
import yfinance as yf


DART_BASE = "https://opendart.fss.or.kr/api"


def dart_get(params: dict, timeout: tuple[int, int]):
    """Keep credential-bearing request URLs out of surfaced exception chains."""
    try:
        response = requests.get(f"{DART_BASE}/alotMatter.json", params=params, timeout=timeout)
        response.raise_for_status()
        return response
    except requests.RequestException:
        raise RuntimeError("OpenDART 연결에 실패했습니다.") from None
REPORT_CODE = "11011"
CANDIDATES_FILE = Path(__file__).with_name("dividend_candidates.csv")


@st.cache_data(ttl=24 * 60 * 60, show_spinner=False)
def annual_dps(corp_code: str, year: int, api_key: str) -> float | None:
    response = dart_get(
        {"crtfc_key": api_key, "corp_code": corp_code, "bsns_year": str(year), "reprt_code": REPORT_CODE},
        timeout=(10, 90),
    )
    payload = response.json()
    if payload.get("status") == "013":
        return None
    if payload.get("status") != "000":
        raise RuntimeError(payload.get("message", "DART 배당자료를 조회하지 못했습니다."))
    for row in payload.get("list", []):
        if "".join(str(row.get("stock_knd", "")).split()) != "보통주":
            continue
        if "".join(str(row.get("se", "")).split()) != "주당현금배당금(원)":
            continue
        try:
            value = float(str(row.get("thstrm", "")).replace(",", "").strip())
        except ValueError:
            continue
        if value >= 0:
            return value
    return None


@st.cache_data(ttl=15 * 60, show_spinner=False)
def recent_close(code: str, market: str) -> tuple[float | None, str | None]:
    suffix = ".KQ" if market == "코스닥" else ".KS"
    history = yf.Ticker(f"{code}{suffix}").history(
        period="1mo", interval="1d", auto_adjust=False, actions=False,
        raise_errors=True,
    )
    if history is None or history.empty or "Close" not in history:
        return None, None
    closes = pd.to_numeric(history["Close"], errors="coerce").dropna()
    if closes.empty:
        return None, None
    return float(closes.iloc[-1]), str(pd.Timestamp(closes.index[-1]).date())


@st.cache_data(ttl=15 * 60, show_spinner=False)
def price_history(code: str, market: str, period: str) -> pd.DataFrame:
    suffix = ".KQ" if market == "코스닥" else ".KS"
    history = yf.Ticker(f"{code}{suffix}").history(
        period=period, interval="1d", auto_adjust=False, actions=False,
        raise_errors=True,
    )
    if history is None or history.empty or "Close" not in history:
        return pd.DataFrame()
    return history[["Close"]].dropna()


@st.cache_data(ttl=24 * 60 * 60, show_spinner=False)
def market_cap(code: str, market: str) -> float | None:
    """Read Yahoo Finance market capitalization, with the slower info field as fallback."""
    suffix = ".KQ" if market == "코스닥" else ".KS"
    ticker = yf.Ticker(f"{code}{suffix}")
    try:
        value = ticker.fast_info.get("market_cap")
        if value is not None and float(value) > 0:
            return float(value)
    except Exception:
        pass
    try:
        value = ticker.info.get("marketCap")
        if value is not None and float(value) > 0:
            return float(value)
    except Exception:
        pass
    return None


def render_explorer(companies: pd.DataFrame, api_key: str) -> None:
    st.subheader("배당 종목 탐색")
    st.markdown("배당 종목을 탐색하고 원하는 종목을 포트폴리오에 추가해보세요!")

    with st.form("explorer_search_form"):
        controls = st.columns(4)
        sector_options = ["전체"] + sorted(pd.read_csv(CANDIDATES_FILE, dtype={"종목코드": str, "corp_code": str})["업종"].dropna().unique().tolist())
        sector = controls[0].selectbox("업종", sector_options, key="explorer_sector")
        yield_filter = controls[1].selectbox("배당수익률", ["전체", "1% 이상", "2% 이상", "3% 이상", "5% 이상"], key="explorer_yield")
        payout_filter = controls[2].selectbox("배당 지급 여부", ["전체", "지급"], key="explorer_payout")
        cap_filter = controls[3].selectbox("시가총액 구간", ["전체", "1조 미만", "1~5조", "5~10조", "10조 이상"], key="explorer_cap")
        button_cols = st.columns([5, 1])
        submitted = button_cols[1].form_submit_button("조회", type="primary", use_container_width=True)

    if submitted:
        st.session_state["explorer_query"] = {
            "sector": sector, "yield_filter": yield_filter,
            "payout_filter": payout_filter, "cap_filter": cap_filter,
        }
        st.session_state.pop("explorer_detail_code", None)
        st.session_state.pop("explorer_detail_select", None)
    query = st.session_state.get("explorer_query")
    if query is None:
        return

    metadata = pd.read_csv(CANDIDATES_FILE, dtype={"종목코드": str, "corp_code": str})
    if {"기업명", "corp_code"}.issubset(metadata.columns):
        catalog = metadata.dropna(subset=["corp_code"]).copy()
    else:
        catalog = metadata.merge(
            companies[["기업명", "종목코드", "corp_code"]], on="종목코드", how="left"
        ).dropna(subset=["corp_code"])
    if len(catalog) < len(metadata):
        st.warning(f"후보 {len(metadata)}개 중 {len(catalog)}개만 DART 기업 목록과 연결됐습니다.")
    if catalog.empty:
        st.warning("DART 기업 목록에서 연결된 후보를 찾지 못했습니다.")
        return

    rows = []
    year = date.today().year - 1
    progress = st.progress(0, text="28개 이내 후보의 주가와 최근 배당자료를 확인하고 있습니다…")
    for index, company in catalog.reset_index(drop=True).iterrows():
        code = company["종목코드"]
        try:
            price, price_date = recent_close(code, company["시장"])
            dps = annual_dps(company["corp_code"], year, api_key)
            cap = market_cap(code, company["시장"])
            rows.append({
                "기업명": company["기업명"], "종목코드": code, "업종": company["업종"],
                "현재 주가(원)": price, "최근 완료연도 DPS(원)": dps,
                "최근 배당수익률(%)": (dps / price * 100) if dps is not None and dps > 0 and price and price > 0 else None,
                "최근 배당 지급": "지급" if dps is not None and dps > 0 else "미확인/미지급",
                "시가총액(원)": cap, "시장": company["시장"], "기준연도": year,
                "종가 기준일": price_date, "corp_code": company["corp_code"],
            })
        except Exception:
            rows.append({
                "기업명": company["기업명"], "종목코드": code, "업종": company["업종"],
                "현재 주가(원)": None, "최근 완료연도 DPS(원)": None,
                "최근 배당수익률(%)": None, "최근 배당 지급": "조회 실패",
                "시가총액(원)": None, "시장": company["시장"], "기준연도": year,
                "종가 기준일": None, "corp_code": company["corp_code"],
            })
        progress.progress((index + 1) / len(catalog), text=f"후보 확인 중… {index + 1}/{len(catalog)}")
    progress.empty()
    data = pd.DataFrame(rows)
    filtered = data.copy()
    if query["sector"] != "전체":
        filtered = filtered[filtered["업종"] == query["sector"]]
    if query["payout_filter"] == "지급":
        filtered = filtered[filtered["최근 배당 지급"] == "지급"]
    if query["yield_filter"] != "전체":
        filtered = filtered[filtered["최근 배당수익률(%)"].ge(float(query["yield_filter"].split("%")[0]))]
    if query["cap_filter"] != "전체":
        trillion = 1_000_000_000_000
        cap = pd.to_numeric(filtered["시가총액(원)"], errors="coerce")
        if query["cap_filter"] == "1조 미만":
            filtered = filtered[cap.lt(trillion)]
        elif query["cap_filter"] == "1~5조":
            filtered = filtered[cap.ge(trillion) & cap.lt(5 * trillion)]
        elif query["cap_filter"] == "5~10조":
            filtered = filtered[cap.ge(5 * trillion) & cap.lt(10 * trillion)]
        else:
            filtered = filtered[cap.ge(10 * trillion)]
    sort_by = st.selectbox(
        "정렬", ["배당수익률 높은 순", "시가총액 높은 순", "기업명 가나다순"],
        key="explorer_sort_after_query",
    )
    sort_col = {"배당수익률 높은 순": "최근 배당수익률(%)", "시가총액 높은 순": "시가총액(원)", "기업명 가나다순": "기업명"}[sort_by]
    if sort_by == "시가총액 높은 순" and filtered[sort_col].notna().sum() == 0:
        filtered = filtered.sort_values("기업명")
    else:
        filtered = filtered.sort_values(sort_col, ascending=sort_by == "기업명 가나다순", na_position="last")
    if filtered.empty:
        st.info("조건에 맞는 후보가 없습니다. 필터를 바꿔 보세요.")
        return

    display = filtered[["기업명", "종목코드", "현재 주가(원)", "최근 완료연도 DPS(원)", "최근 배당수익률(%)", "최근 배당 지급", "시가총액(원)"]]
    st.dataframe(display, hide_index=True, use_container_width=True, column_config={
        "현재 주가(원)": st.column_config.NumberColumn(format="₩%,.0f"),
        "최근 완료연도 DPS(원)": st.column_config.NumberColumn(format="₩%,.0f"),
        "최근 배당수익률(%)": st.column_config.NumberColumn(format="%.2f%%"),
        "시가총액(원)": st.column_config.NumberColumn(format="₩%,.0f"),
    })
    labels = [f"{row['기업명']} ({row['종목코드']})" for _, row in filtered.iterrows()]
    st.markdown("기업을 선택하고 상세 정보를 확인한 뒤, 포트폴리오에 추가할지 선택하세요.")
    detail_controls = st.columns([5, 1])
    selected_label = detail_controls[0].selectbox(
        "상세 기업 선택", labels, key="explorer_detail_select",
        label_visibility="collapsed",
    )
    selected_row = filtered.iloc[labels.index(selected_label)]
    selected_code = selected_row["종목코드"]
    if detail_controls[1].button("조회", key="explorer_detail_submit", type="primary", use_container_width=True):
        st.session_state["explorer_detail_code"] = selected_code
    if st.session_state.get("explorer_detail_code") != selected_code:
        return
    detail = selected_row
    st.markdown(f"### {detail['기업명']} ({detail['종목코드']})")
    metrics = st.columns(3)
    metrics[0].metric("최근 주가", f"₩{detail['현재 주가(원)']:,.0f}" if pd.notna(detail["현재 주가(원)"]) else "자료 없음")
    metrics[1].metric("최근 완료연도 DPS", f"₩{detail['최근 완료연도 DPS(원)']:,.0f}" if pd.notna(detail["최근 완료연도 DPS(원)"]) else "자료 없음")
    metrics[2].metric("배당수익률", f"{detail['최근 배당수익률(%)']:.2f}%" if pd.notna(detail["최근 배당수익률(%)"]) else "자료 없음")

    period_label = st.radio("주가 추이", ["1년", "3년", "5년"], horizontal=True, key="explorer_period")
    period = {"1년": "1y", "3년": "3y", "5년": "5y"}[period_label]
    left, right = st.columns(2)
    with left:
        try:
            prices = price_history(detail["종목코드"], detail["시장"], period)
            if prices.empty:
                st.info("선택한 기간의 주가 데이터가 없습니다.")
            else:
                price_chart = px.line(
                    prices, y="Close", title=f"주가 추이 ({period_label})",
                    labels={"Close": "종가(원)"},
                )
                price_chart.update_traces(line={"color": "#8F5738", "width": 3})
                price_chart.update_layout(
                    paper_bgcolor="#fff8f2", plot_bgcolor="#fff8f2",
                    font=dict(color="#51372d"),
                    xaxis=dict(gridcolor="#eadfce", zerolinecolor="#d9c8b4"),
                    yaxis=dict(gridcolor="#eadfce", zerolinecolor="#d9c8b4"),
                )
                st.plotly_chart(price_chart, use_container_width=True)
        except Exception:
            st.warning("주가 이력을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.")

    history_rows = []
    for history_year in range(year - 4, year + 1):
        try:
            dps = annual_dps(detail["corp_code"], history_year, api_key)
            if dps is not None:
                history_rows.append({"사업연도": history_year, "DPS(원)": dps})
        except Exception:
            continue
    with right:
        if history_rows:
            history = pd.DataFrame(history_rows)
            dps_chart = px.bar(
                history, x="사업연도", y="DPS(원)", title="연도별 보통주 현금 DPS",
                color_discrete_sequence=["#CBAE7A"],
            )
            dps_chart.update_layout(
                paper_bgcolor="#fff8f2", plot_bgcolor="#fff8f2",
                font=dict(color="#51372d"),
                xaxis=dict(gridcolor="#eadfce", zerolinecolor="#d9c8b4"),
                yaxis=dict(gridcolor="#eadfce", zerolinecolor="#d9c8b4"),
            )
            st.plotly_chart(dps_chart, use_container_width=True)
        else:
            st.info("배당 이력을 확인할 수 없습니다.")

    if st.button("내 포트폴리오에 추가", key=f"add_{detail['종목코드']}", type="primary"):
        portfolio = st.session_state.setdefault("portfolio_codes", [])
        code = detail["종목코드"]
        if code in portfolio:
            st.info("이미 포트폴리오에 추가된 기업입니다.")
        elif len(portfolio) >= 10:
            st.warning("포트폴리오에는 최대 10개 기업까지 추가할 수 있습니다.")
        else:
            portfolio.append(code)
            selection = st.session_state.setdefault("simulation_selection", [])
            label = f"{detail['기업명']} ({code})"
            if label not in selection:
                selection.append(label)
            st.success("포트폴리오에 추가했습니다. 시뮬레이션 화면에서 확인할 수 있습니다.")
