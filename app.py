import glob
import io
import json
import os
import re
from typing import List, Optional, Tuple

import pandas as pd
import plotly.express as px
import streamlit as st

st.set_page_config(
    page_title="MEP BIM Quantity Dashboard | PEA Nakhon Pathom",
    page_icon="🏗️",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ==============================================================================
# CONFIGURATION & MAPPINGS
# ==============================================================================
DISCIPLINE_LABELS = {
    "FP": "FP - ระบบป้องกันอัคคีภัย",
    "SN": "SN - ระบบสุขาภิบาล",
    "AC": "AC - ระบบปรับอากาศและระบายอากาศ",
    "EE": "EE - ระบบไฟฟ้าและสื่อสาร",
    "UNCLASSIFIED": "อื่นๆ / ยังไม่ระบุหมวด",
}

DISCIPLINE_COLORS = {
    "FP": "#DC2626",  # Crimson Red
    "SN": "#2563EB",  # Royal Blue
    "AC": "#0D9488",  # Teal
    "EE": "#F59E0B",  # Amber Gold
    "UNCLASSIFIED": "#64748B",  # Slate
}

DISCIPLINE_ORDER = ["FP", "SN", "AC", "EE", "UNCLASSIFIED"]

BUILDING_PATTERNS = [
    (r"building[\s_-]*a\b", "อาคารหลัก (Building A)"),
    (r"building[\s_-]*b\b", "อาคารจอดรถ (Building B)"),
    (r"building[\s_-]*c\b", "อาคารหอพัก (Building C)"),
    (r"building[\s_-]*d\b", "อาคารจัดเลี้ยง (Building D)"),
    (r"_all_(fp|sn|ac|ee)\b", "รวมทุกอาคาร (All Buildings)"),
]

REQUIRED_COLUMNS = [
    "Source_File",
    "Discipline",
    "Category",
    "Sub_Type",
    "System_Class",
    "System_Type",
    "Family",
    "Type",
    "Size_Spec",
    "Unit",
    "Qty_Count",
    "Total_Length_m",
    "Total_Area_SqFt",
]


# ==============================================================================
# HELPER FUNCTIONS (DATA LOADING, CLEANING & SORTING)
# ==============================================================================
def extract_building_name(source_file: str) -> str:
    """แปลงชื่อไฟล์โมเดลต้นทางเป็นชื่ออาคารอ่านง่าย"""
    clean_name = str(source_file).replace("\ufeff", "").strip()
    lower_name = clean_name.lower()
    for pattern, label in BUILDING_PATTERNS:
        if re.search(pattern, lower_name):
            return label
    return clean_name if clean_name else "ไม่ระบุอาคาร"


def natural_size_key(val: str) -> Tuple:
    """จัดเรียงขนาดท่อ/ท่อลมตามค่าตัวเลขจริง (เช่น 25 -> 32 -> 40 -> 100 -> 150)"""
    text = str(val).strip()
    parts = re.split(r"(\d+(?:\.\d+)?)", text)
    key = []
    for p in parts:
        if re.match(r"^\d+(?:\.\d+)?$", p):
            key.append((0, float(p)))
        else:
            key.append((1, p.lower()))
    return tuple(key)


def clean_boq_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """ทำความสะอาดข้อมูล ลบอักขระ BOM แปลงชนิดข้อมูล และเพิ่มคอลัมน์ช่วยแสดงผล"""
    df = df.copy()
    df.columns = [str(c).replace("\ufeff", "").strip() for c in df.columns]

    missing_cols = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing_cols:
        raise ValueError(
            f"รูปแบบไฟล์ไม่ตรงกับโครงสร้าง MEP_BOQ_Summary (ขาดคอลัมน์: {', '.join(missing_cols)})"
        )

    str_cols = [
        "Source_File",
        "Discipline",
        "Category",
        "Sub_Type",
        "System_Class",
        "System_Type",
        "Family",
        "Type",
        "Size_Spec",
        "Unit",
    ]
    for col in str_cols:
        df[col] = (
            df[col]
            .fillna("-")
            .astype(str)
            .str.replace("\ufeff", "", regex=False)
            .str.strip()
        )
        df.loc[df[col] == "", col] = "-"

    df["Qty_Count"] = pd.to_numeric(df["Qty_Count"], errors="coerce").fillna(0).astype(int)
    df["Total_Length_m"] = pd.to_numeric(df["Total_Length_m"], errors="coerce").fillna(0.0)
    df["Total_Area_SqFt"] = pd.to_numeric(df["Total_Area_SqFt"], errors="coerce").fillna(0.0)
    if "Total_Cost_THB" in df.columns:
        df["Total_Cost_THB"] = pd.to_numeric(df["Total_Cost_THB"], errors="coerce").fillna(0.0)
    else:
        df["Total_Cost_THB"] = 0.0

    df["อาคาร"] = df["Source_File"].apply(extract_building_name)
    df["ระบบงาน"] = df["Discipline"].map(DISCIPLINE_LABELS).fillna(df["Discipline"])
    return df


def load_boq_from_bytes(file_bytes: bytes, filename: str) -> Tuple[pd.DataFrame, dict]:
    """อ่านไฟล์ CSV หรือ JSON จาก File Uploader หรือไฟล์ในเครื่อง"""
    meta = {"filename": filename, "generated_at": "-", "host_document": "-"}
    lower_name = filename.lower()

    if lower_name.endswith(".json"):
        payload = json.loads(file_bytes.decode("utf-8-sig"))
        if isinstance(payload, dict) and "records" in payload:
            meta["generated_at"] = payload.get("generated_at", "-")
            meta["host_document"] = payload.get("host_document", "-")
            df_raw = pd.DataFrame(payload["records"])
        elif isinstance(payload, list):
            df_raw = pd.DataFrame(payload)
        else:
            raise ValueError("โครงสร้างไฟล์ JSON ไม่ถูกต้อง (ไม่พบ key 'records')")
    else:
        df_raw = pd.read_csv(io.BytesIO(file_bytes), encoding="utf-8-sig")

    return clean_boq_dataframe(df_raw), meta


def find_latest_local_boq_file() -> Optional[str]:
    """ค้นหาไฟล์ MEP_BOQ_Summary_*.csv หรือ .json ล่าสุดในโฟลเดอร์เดียวกับ app.py"""
    search_dirs = [os.path.dirname(os.path.abspath(__file__)), os.getcwd()]
    candidates: List[str] = []
    for d in dict.fromkeys(search_dirs):
        if not os.path.isdir(d):
            continue
        candidates.extend(glob.glob(os.path.join(d, "MEP_BOQ_Summary_*.csv")))
        candidates.extend(glob.glob(os.path.join(d, "MEP_BOQ_Summary_*.json")))

    if not candidates:
        return None
    candidates.sort(key=lambda p: (os.path.getmtime(p), os.path.basename(p)), reverse=True)
    return candidates[0]


@st.cache_data(show_spinner=False)
def load_local_boq_cached(filepath: str, mtime: float) -> Tuple[pd.DataFrame, dict]:
    with open(filepath, "rb") as f:
        return load_boq_from_bytes(f.read(), os.path.basename(filepath))


def find_latest_progress_file() -> Optional[str]:
    """ค้นหาไฟล์ project_progress_*.json ล่าสุดในโฟลเดอร์เดียวกับ app.py"""
    search_dirs = [os.path.dirname(os.path.abspath(__file__)), os.getcwd()]
    candidates: List[str] = []
    for d in dict.fromkeys(search_dirs):
        if os.path.isdir(d):
            candidates.extend(glob.glob(os.path.join(d, "project_progress_*.json")))
    if not candidates:
        return None
    candidates.sort(key=lambda p: (os.path.getmtime(p), os.path.basename(p)), reverse=True)
    return candidates[0]


@st.cache_data(show_spinner=False)
def load_progress_cached(filepath: str, mtime: float) -> dict:
    with open(filepath, "r", encoding="utf-8") as f:
        return json.load(f)


# ==============================================================================
# CHART BUILDERS (PLOTLY)
# ==============================================================================
def build_building_comparison_chart(df: pd.DataFrame, metric_choice: str):
    """กราฟเปรียบเทียบปริมาณงานแยกตามอาคาร"""
    if metric_choice == "ความยาวท่อ (เมตร)":
        sub = df[df["Category"] == "Pipes"]
        val_col, unit_lbl, fmt = "Total_Length_m", "ความยาวรวม (เมตร)", ",.1f"
    elif metric_choice == "จำนวนข้อต่อ (ชิ้น)":
        sub = df[df["Category"] == "Pipe Fittings"]
        val_col, unit_lbl, fmt = "Qty_Count", "จำนวนรวม (ชิ้น)", ",.0f"
    elif metric_choice == "พื้นที่ท่อลม (ตร.ฟ.)":
        sub = df[df["Category"] == "Ducts"]
        val_col, unit_lbl, fmt = "Total_Area_SqFt", "พื้นที่ผิวรวม (ตร.ฟ.)", ",.1f"
    elif metric_choice == "ท่อและฟิตติ้งไฟฟ้า (ชิ้น)":
        sub = df[df["Category"].isin(["Conduits", "Conduit Fittings"])]
        val_col, unit_lbl, fmt = "Qty_Count", "จำนวนรวม (ชิ้น)", ",.0f"
    else:
        sub = df[df["Category"].isin(["Plumbing Fixtures", "Air Terminals"])]
        val_col, unit_lbl, fmt = "Qty_Count", "จำนวนรวม (ชุด)", ",.0f"

    if sub.empty or sub[val_col].sum() == 0:
        return None

    grp = sub.groupby(["อาคาร", "Discipline"], as_index=False)[val_col].sum()
    bldg_order = sorted(grp["อาคาร"].unique().tolist())

    fig = px.bar(
        grp,
        x="อาคาร",
        y=val_col,
        color="Discipline",
        barmode="group",
        category_orders={"อาคาร": bldg_order, "Discipline": DISCIPLINE_ORDER},
        color_discrete_map=DISCIPLINE_COLORS,
        labels={"อาคาร": "อาคาร", val_col: unit_lbl, "Discipline": "ระบบงาน"},
        text_auto=fmt,
    )
    fig.update_traces(textposition="outside", cliponaxis=False)
    fig.update_layout(
        height=390,
        margin=dict(l=10, r=10, t=25, b=10),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        yaxis_title=unit_lbl,
        xaxis_title="",
    )
    return fig


def build_pipe_by_diameter_chart(df: pd.DataFrame):
    """กราฟความยาวท่อแยกตามขนาดเส้นผ่านศูนย์กลาง (เรียงเล็ก -> ใหญ่)"""
    pipes = df[df["Category"] == "Pipes"]
    if pipes.empty or pipes["Total_Length_m"].sum() == 0:
        return None

    grp = pipes.groupby(["Size_Spec", "Discipline"], as_index=False)["Total_Length_m"].sum()
    size_order = sorted(grp["Size_Spec"].unique().tolist(), key=natural_size_key)

    fig = px.bar(
        grp,
        x="Size_Spec",
        y="Total_Length_m",
        color="Discipline",
        barmode="stack",
        category_orders={"Size_Spec": size_order, "Discipline": DISCIPLINE_ORDER},
        color_discrete_map=DISCIPLINE_COLORS,
        labels={"Size_Spec": "ขนาดท่อ (DIA)", "Total_Length_m": "ความยาวรวม (เมตร)", "Discipline": "ระบบงาน"},
        text_auto=",.1f",
    )
    fig.update_traces(textposition="auto")
    fig.update_layout(
        height=390,
        margin=dict(l=10, r=10, t=25, b=10),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        yaxis_title="ความยาวรวม (เมตร)",
        xaxis_title="ขนาดเส้นผ่านศูนย์กลางท่อ (DIA)",
    )
    return fig


def build_fittings_breakdown_chart(df: pd.DataFrame):
    """กราฟจำนวนข้อต่อท่อแยกตามชนิดย่อย (Sub_Type)"""
    fittings = df[df["Category"] == "Pipe Fittings"]
    if fittings.empty or fittings["Qty_Count"].sum() == 0:
        return None

    grp = fittings.groupby(["Sub_Type", "Discipline"], as_index=False)["Qty_Count"].sum()
    order = (
        grp.groupby("Sub_Type")["Qty_Count"]
        .sum()
        .sort_values(ascending=True)
        .index.tolist()
    )

    fig = px.bar(
        grp,
        x="Qty_Count",
        y="Sub_Type",
        color="Discipline",
        orientation="h",
        category_orders={"Sub_Type": order, "Discipline": DISCIPLINE_ORDER},
        color_discrete_map=DISCIPLINE_COLORS,
        labels={"Qty_Count": "จำนวนรวม (ชิ้น)", "Sub_Type": "ชนิดข้อต่อ", "Discipline": "ระบบงาน"},
        text_auto=",.0f",
    )
    fig.update_layout(
        height=360,
        margin=dict(l=10, r=10, t=20, b=10),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        xaxis_title="จำนวนรวม (ชิ้น)",
        yaxis_title="",
    )
    return fig


def build_duct_area_chart(df: pd.DataFrame):
    """กราฟพื้นที่ท่อลม AC (ตร.ฟ.) แยกตามประเภทท่อลมและระบบย่อย"""
    ducts = df[df["Category"] == "Ducts"]
    if ducts.empty or ducts["Total_Area_SqFt"].sum() == 0:
        return None

    grp = ducts.groupby(["Type", "System_Type"], as_index=False)["Total_Area_SqFt"].sum()
    type_order = (
        grp.groupby("Type")["Total_Area_SqFt"]
        .sum()
        .sort_values(ascending=False)
        .index.tolist()
    )

    fig = px.bar(
        grp,
        x="Type",
        y="Total_Area_SqFt",
        color="System_Type",
        barmode="stack",
        category_orders={"Type": type_order},
        labels={"Type": "ประเภทท่อลม (Duct Type)", "Total_Area_SqFt": "พื้นที่ผิวรวม (ตร.ฟ.)", "System_Type": "ระบบลม"},
        text_auto=",.1f",
    )
    fig.update_layout(
        height=360,
        margin=dict(l=10, r=10, t=20, b=10),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        yaxis_title="พื้นที่ผิวรวม (ตร.ฟ.)",
        xaxis_title="ประเภทท่อลม (Duct Type)",
    )
    return fig


# ==============================================================================
# MAIN STREAMLIT APPLICATION
# ==============================================================================
def main():
    st.title("🏗️ 5D MEP BIM Quantity & Progress Dashboard")
    st.caption(
        "ระบบสรุปปริมาณงานและติดตามความคืบหน้าโมเดล Revit (FP / SN / AC / EE) | โครงการสถาบันวิชาการ กฟภ. นครปฐม"
    )

    # --- Sidebar: File Loader ---
    with st.sidebar:
        st.header("📂 แหล่งข้อมูลจาก Revit")
        uploaded_file = st.file_uploader(
            "อัปโหลด MEP_BOQ_Summary (.csv หรือ .json)",
            type=["csv", "json"],
            help="ไฟล์ที่ได้จากการกดปุ่ม MEP Quick BOQ ในไฟล์ Combine บน pyRevit",
        )

        df_raw = None
        meta = {}

        if uploaded_file is not None:
            try:
                df_raw, meta = load_boq_from_bytes(uploaded_file.getvalue(), uploaded_file.name)
                st.success(f"โหลดไฟล์อัปโหลดแล้ว: {uploaded_file.name}")
            except Exception as exc:
                st.error(f"ไม่สามารถอ่านไฟล์ได้: {exc}")
                st.stop()
        else:
            latest_path = find_latest_local_boq_file()
            if latest_path:
                try:
                    df_raw, meta = load_local_boq_cached(latest_path, os.path.getmtime(latest_path))
                    st.info(f"โหลดไฟล์ล่าสุดในเครื่องอัตโนมัติ:\n`{os.path.basename(latest_path)}`")
                except Exception as exc:
                    st.error(f"ไม่สามารถอ่านไฟล์ในเครื่องได้: {exc}")
                    st.stop()
            else:
                st.warning(
                    "ยังไม่พบไฟล์ `MEP_BOQ_Summary_*.csv` ในโฟลเดอร์นี้ กรุณาอัปโหลดไฟล์ด้านบน"
                )
                st.stop()

        st.divider()
        st.header("🎛️ ตัวกรองข้อมูล (Filters)")

        # 1. อาคาร (Building)
        buildings = ["ทั้งหมด"] + sorted(df_raw["อาคาร"].unique().tolist())
        sel_building = st.selectbox("อาคาร (Building)", buildings)
        df = df_raw.copy()
        if sel_building != "ทั้งหมด":
            df = df[df["อาคาร"] == sel_building]

        # 2. ระบบงาน (Discipline)
        avail_disc = [d for d in DISCIPLINE_ORDER if d in df["Discipline"].unique()]
        sel_disc = st.multiselect(
            "ระบบงาน (Discipline)",
            options=avail_disc,
            default=avail_disc,
            format_func=lambda x: DISCIPLINE_LABELS.get(x, x),
        )
        df = df[df["Discipline"].isin(sel_disc)]

        # 3. หมวดวัสดุ (Category)
        avail_cats = sorted(df["Category"].unique().tolist())
        sel_cats = st.multiselect("หมวดวัสดุ (Category)", options=avail_cats, default=avail_cats)
        df = df[df["Category"].isin(sel_cats)]

        # 4. ชนิดย่อย (Sub_Type)
        avail_subtypes = sorted(df["Sub_Type"].unique().tolist())
        sel_subtypes = st.multiselect("ชนิดย่อย (Sub-Type)", options=avail_subtypes, default=avail_subtypes)
        df = df[df["Sub_Type"].isin(sel_subtypes)]

        # 5. ระบบย่อย (System_Type)
        sys_types = ["ทั้งหมด"] + sorted(df["System_Type"].unique().tolist())
        sel_sys_type = st.selectbox("ระบบย่อย (System Type)", sys_types)
        if sel_sys_type != "ทั้งหมด":
            df = df[df["System_Type"] == sel_sys_type]

        st.divider()
        st.caption(
            f"ไฟล์ต้นทางในตัวกรอง: {df['Source_File'].nunique()} ไฟล์ | "
            f"รายการสรุป: {len(df):,} แถว"
        )

    if df.empty:
        st.warning("ไม่พบข้อมูลตามเงื่อนไขที่เลือก กรุณาปรับตัวกรองด้านซ้ายมือ")
        st.stop()

    # ==========================================================================
    # KPI CARDS
    # ==========================================================================
    pipes_df = df[df["Category"] == "Pipes"]
    fittings_df = df[df["Category"] == "Pipe Fittings"]
    ducts_df = df[df["Category"] == "Ducts"]
    duct_fit_df = df[df["Category"] == "Duct Fittings"]
    conduits_df = df[df["Category"] == "Conduits"]
    conduit_fit_df = df[df["Category"] == "Conduit Fittings"]
    fixtures_df = df[df["Category"] == "Plumbing Fixtures"]
    terminals_df = df[df["Category"] == "Air Terminals"]

    total_pipe_len = pipes_df["Total_Length_m"].sum()
    fp_pipe_len = pipes_df[pipes_df["Discipline"] == "FP"]["Total_Length_m"].sum()
    sn_pipe_len = pipes_df[pipes_df["Discipline"] == "SN"]["Total_Length_m"].sum()
    ac_pipe_len = pipes_df[pipes_df["Discipline"] == "AC"]["Total_Length_m"].sum()

    total_fittings = int(fittings_df["Qty_Count"].sum())
    tee_cnt = int(fittings_df[fittings_df["Sub_Type"].str.contains("Tee|Wye", case=False, na=False)]["Qty_Count"].sum())
    elbow_cnt = int(fittings_df[fittings_df["Sub_Type"].str.contains("Elbow", case=False, na=False)]["Qty_Count"].sum())
    reducer_cnt = int(fittings_df[fittings_df["Sub_Type"].str.contains("Reducer", case=False, na=False)]["Qty_Count"].sum())

    total_duct_area = ducts_df["Total_Area_SqFt"].sum() + duct_fit_df["Total_Area_SqFt"].sum()
    total_duct_len = ducts_df["Total_Length_m"].sum()
    total_duct_fit = int(duct_fit_df["Qty_Count"].sum())

    conduit_cnt = int(conduits_df["Qty_Count"].sum())
    conduit_fit_cnt = int(conduit_fit_df["Qty_Count"].sum())
    total_ee = conduit_cnt + conduit_fit_cnt
    total_cost = df["Total_Cost_THB"].sum()

    k1, k2, k3, k4 = st.columns(4)
    k1.metric(
        label="ความยาวท่อรวม (Pipes)",
        value=f"{total_pipe_len:,.2f} ม.",
        delta=f"FP: {fp_pipe_len:,.1f} | SN: {sn_pipe_len:,.1f} | AC: {ac_pipe_len:,.1f} ม.",
        delta_color="off",
    )
    k2.metric(
        label="จำนวนข้อต่อท่อรวม (Pipe Fittings)",
        value=f"{total_fittings:,} ชิ้น",
        delta=f"สามทาง {tee_cnt:,} | ข้องอ {elbow_cnt:,} | ข้อลด {reducer_cnt:,}",
        delta_color="off",
    )
    k3.metric(
        label="พื้นที่ท่อลมรวม (AC Ducts + Fittings)",
        value=f"{total_duct_area:,.2f} ตร.ฟ.",
        delta=f"ท่อลม {total_duct_len:,.1f} ม. | ฟิตติ้ง {total_duct_fit:,} ชิ้น",
        delta_color="off",
    )
    k4.metric(
        label="ระบบไฟฟ้า (EE) & 5D Costing",
        value=f"{total_ee:,} ชิ้น" if total_ee > 0 else f"฿{total_cost:,.0f}",
        delta=f"คอนดูท {conduit_cnt:,} | ฟิตติ้ง {conduit_fit_cnt:,} | ฿{total_cost:,.2f}",
        delta_color="off",
    )

    st.divider()

    # ==========================================================================
    # CHARTS ROW 1: BUILDING COMPARISON & PIPE DIAMETER BREAKDOWN
    # ==========================================================================
    c1, c2 = st.columns([1.05, 1.15])

    with c1:
        st.subheader("🏢 เปรียบเทียบปริมาณงานแยกตามอาคาร")
        metric_choice = st.radio(
            "เลือกหน่วยที่ต้องการเปรียบเทียบ:",
            options=[
                "ความยาวท่อ (เมตร)",
                "จำนวนข้อต่อ (ชิ้น)",
                "พื้นที่ท่อลม (ตร.ฟ.)",
                "ท่อและฟิตติ้งไฟฟ้า (ชิ้น)",
            ],
            horizontal=True,
            label_visibility="collapsed",
        )
        fig_bldg = build_building_comparison_chart(df, metric_choice)
        if fig_bldg is not None:
            st.plotly_chart(fig_bldg, use_container_width=True)
        else:
            st.info(f"ไม่มีข้อมูล '{metric_choice}' ในตัวกรองปัจจุบัน")

    with c2:
        st.subheader("📏 ความยาวท่อแยกตามขนาด (DIA)")
        st.caption("เรียงจากขนาดเล็กไปใหญ่ แยกสีตามระบบงาน (FP / SN)")
        fig_dia = build_pipe_by_diameter_chart(df)
        if fig_dia is not None:
            st.plotly_chart(fig_dia, use_container_width=True)
        else:
            st.info("ไม่มีข้อมูลท่อ (Pipes) ในตัวกรองปัจจุบัน")

    # ==========================================================================
    # CHARTS ROW 2: FITTINGS BREAKDOWN & AC DUCT AREA
    # ==========================================================================
    fig_fit = build_fittings_breakdown_chart(df)
    fig_duct = build_duct_area_chart(df)

    if fig_fit is not None or fig_duct is not None:
        st.divider()
        c3, c4 = st.columns(2)
        with c3:
            st.subheader("🔩 จำนวนข้อต่อท่อแยกตามชนิด (Fittings)")
            if fig_fit is not None:
                st.plotly_chart(fig_fit, use_container_width=True)
            else:
                st.info("ไม่มีข้อมูลข้อต่อท่อ (Pipe Fittings) ในตัวกรองปัจจุบัน")
        with c4:
            st.subheader("❄️ พื้นที่ท่อลม AC แยกตามประเภทท่อลม (ตร.ฟ.)")
            if fig_duct is not None:
                st.plotly_chart(fig_duct, use_container_width=True)
            else:
                st.info("ไม่มีข้อมูลท่อลม (Ducts) ในตัวกรองปัจจุบัน")

    st.divider()

    # ==========================================================================
    # SUMMARY TABLES (5 TABS: PROGRESS, PIPES, AC, EE, RAW)
    # ==========================================================================
    tab_prog, tab_pipe, tab_ac, tab_ee, tab_raw = st.tabs(
        [
            "✅ ความคืบหน้า Checklist (FP / AC / SN / EE)",
            "📋 งานท่อและข้อต่อ (FP & SN)",
            "❄️ งานปรับอากาศและระบายอากาศ (AC)",
            "⚡ งานระบบไฟฟ้า (EE)",
            "🔍 ตารางข้อมูลละเอียดทั้งหมด",
        ]
    )

    with tab_prog:
        prog_path = find_latest_progress_file()
        if prog_path:
            prog_data = load_progress_cached(prog_path, os.path.getmtime(prog_path))
            wc = prog_data.get("weekly_comparison", {})
            st.markdown(f"#### ภาพรวมความคืบหน้าโครงการ — {prog_data.get('week_label', '-')}")
            p1, p2, p3 = st.columns(3)
            delta_el = wc.get("delta_elements", 0)
            prev_el = wc.get("prev_total_elements", 1)
            pct_grow = (delta_el / prev_el * 100.0) if prev_el else 0.0
            p1.metric("ชิ้นงาน MEP รวม (6 ตาราง BOQ)", f"{wc.get('curr_total_elements', 0):,} ชิ้น", f"+{delta_el:,} ชิ้น (+{pct_grow:.2f}% จากสัปดาห์ก่อน)")
            p2.metric("ความยาวท่อรวมทั้งหมด", f"{wc.get('curr_pipe_m', 0):,.2f} ม.", f"+{wc.get('curr_pipe_m', 0) - wc.get('prev_pipe_m', 0):,.2f} ม. จากสัปดาห์ก่อน")
            p3.metric("มูลค่าเบื้องต้น (5D Costing)", f"฿{wc.get('curr_cost_thb', 0):,.2f}", f"+฿{wc.get('curr_cost_thb', 0) - wc.get('prev_cost_thb', 0):,.2f} จากสัปดาห์ก่อน")

            chk_rows = [
                {
                    "ระบบงาน": c["label"],
                    "รหัส": c["code"],
                    "เสร็จแล้ว (แผ่น)": c["done"],
                    "ทั้งหมด (แผ่น)": c["total"],
                    "คงเหลือ (แผ่น)": c["remaining"],
                    "ความคืบหน้า (%)": c["pct"],
                }
                for c in prog_data.get("checklists", [])
            ]
            chk_df = pd.DataFrame(chk_rows)
            col_cl, col_cr = st.columns([1.1, 1.0])
            with col_cl:
                st.dataframe(
                    chk_df.drop(columns=["รหัส"]),
                    use_container_width=True,
                    hide_index=True,
                    column_config={
                        "ความคืบหน้า (%)": st.column_config.ProgressColumn("ความคืบหน้า (%)", min_value=0, max_value=100, format="%.2f%%"),
                    },
                )
            with col_cr:
                fig_chk = px.bar(
                    chk_df, x="รหัส", y="ความคืบหน้า (%)", color="รหัส",
                    color_discrete_map=DISCIPLINE_COLORS, text_auto=".2f",
                    labels={"รหัส": "ระบบงาน", "ความคืบหน้า (%)": "ความคืบหน้า (%)"},
                )
                fig_chk.update_layout(height=280, margin=dict(l=10, r=10, t=15, b=10), showlegend=False, yaxis_range=[0, 105])
                st.plotly_chart(fig_chk, use_container_width=True)

            sel_chk_sys = st.selectbox("ดูรายละเอียดแผ่นแบบใน Checklist:", [c["label"] for c in prog_data.get("checklists", [])])
            chosen = next((c for c in prog_data["checklists"] if c["label"] == sel_chk_sys), None)
            if chosen:
                st.dataframe(
                    pd.DataFrame(chosen["items"]),
                    use_container_width=True,
                    hide_index=True,
                    column_config={
                        "building": "หมวด / อาคาร",
                        "drawing_no": "รหัสแบบ",
                        "description": "รายละเอียดแบบ",
                        "scale": "มาตราส่วน",
                        "done": st.column_config.CheckboxColumn("เสร็จแล้ว"),
                        "note": "หมายเหตุ",
                    },
                )
        else:
            st.info("ยังไม่พบไฟล์ `project_progress_*.json` ในโฟลเดอร์แอป")

    with tab_pipe:
        st.markdown("#### 1. สรุปความยาวท่อแยกตามขนาด (Pipes)")
        if not pipes_df.empty:
            pipe_summary = (
                pipes_df.groupby(
                    ["Discipline", "System_Type", "Type", "Size_Spec"], as_index=False
                )
                .agg(
                    จำนวนท่อน=("Qty_Count", "sum"),
                    ความยาวรวม_ม=("Total_Length_m", "sum"),
                )
            )
            pipe_summary["_sort_size"] = pipe_summary["Size_Spec"].apply(natural_size_key)
            pipe_summary = pipe_summary.sort_values(
                ["Discipline", "System_Type", "Type", "_sort_size"]
            ).drop(columns=["_sort_size"])

            st.dataframe(
                pipe_summary,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Discipline": "ระบบ",
                    "System_Type": "System Type",
                    "Type": "ชนิดท่อ (Pipe Type)",
                    "Size_Spec": "ขนาด (DIA)",
                    "จำนวนท่อน": st.column_config.NumberColumn("จำนวนท่อน", format="%,d"),
                    "ความยาวรวม_ม": st.column_config.NumberColumn("ความยาวรวม (ม.)", format="%,.2f"),
                },
            )
        else:
            st.info("ไม่มีรายการท่อ (Pipes) ในตัวกรองปัจจุบัน")

        st.markdown("#### 2. สรุปจำนวนข้อต่อท่อแยกตามชนิดและขนาด (Pipe Fittings)")
        if not fittings_df.empty:
            fit_summary = (
                fittings_df.groupby(
                    ["Discipline", "Sub_Type", "Family", "Type", "Size_Spec"], as_index=False
                )
                .agg(จำนวนรวม_ชิ้น=("Qty_Count", "sum"))
            )
            fit_summary["_sort_size"] = fit_summary["Size_Spec"].apply(natural_size_key)
            fit_summary = fit_summary.sort_values(
                ["Discipline", "Sub_Type", "Family", "_sort_size"]
            ).drop(columns=["_sort_size"])

            st.dataframe(
                fit_summary,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Discipline": "ระบบ",
                    "Sub_Type": "ชนิดข้อต่อ",
                    "Family": "Family",
                    "Type": "Type",
                    "Size_Spec": "ขนาด (Size)",
                    "จำนวนรวม_ชิ้น": st.column_config.NumberColumn("จำนวนรวม (ชิ้น)", format="%,d"),
                },
            )
        else:
            st.info("ไม่มีรายการข้อต่อท่อ (Pipe Fittings) ในตัวกรองปัจจุบัน")

        if not fixtures_df.empty:
            st.markdown("#### 3. สรุปรายการสุขภัณฑ์ (Plumbing Fixtures)")
            fix_summary = (
                fixtures_df.groupby(["อาคาร", "Family", "Type", "Size_Spec"], as_index=False)
                .agg(จำนวนรวม_ชุด=("Qty_Count", "sum"))
                .sort_values(["อาคาร", "Family", "Type"])
            )
            st.dataframe(
                fix_summary,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Size_Spec": "ขนาด",
                    "จำนวนรวม_ชุด": st.column_config.NumberColumn("จำนวนรวม (ชุด)", format="%,d"),
                },
            )

    with tab_ac:
        st.markdown("#### 1. สรุปภาพรวมพื้นที่ท่อลมแยกตามประเภทท่อลม (Duct Type Summary)")
        if not ducts_df.empty:
            duct_type_sum = (
                ducts_df.groupby(["อาคาร", "System_Type", "Type"], as_index=False)
                .agg(
                    จำนวนท่อน=("Qty_Count", "sum"),
                    ความยาวรวม_ม=("Total_Length_m", "sum"),
                    พื้นที่รวม_ตรฟ=("Total_Area_SqFt", "sum"),
                )
                .sort_values(["อาคาร", "พื้นที่รวม_ตรฟ"], ascending=[True, False])
            )
            st.dataframe(
                duct_type_sum,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "System_Type": "ระบบลม (System Type)",
                    "Type": "ประเภทท่อลม (Duct Type)",
                    "จำนวนท่อน": st.column_config.NumberColumn("จำนวนท่อน", format="%,d"),
                    "ความยาวรวม_ม": st.column_config.NumberColumn("ความยาวรวม (ม.)", format="%,.2f"),
                    "พื้นที่รวม_ตรฟ": st.column_config.NumberColumn("พื้นที่รวม (ตร.ฟ.)", format="%,.2f"),
                },
            )

            st.markdown("#### 2. รายละเอียดท่อลมแยกตามขนาดหน้าตัด (Width x Height)")
            duct_size_sum = (
                ducts_df.groupby(["System_Type", "Sub_Type", "Type", "Size_Spec"], as_index=False)
                .agg(
                    จำนวนท่อน=("Qty_Count", "sum"),
                    ความยาวรวม_ม=("Total_Length_m", "sum"),
                    พื้นที่รวม_ตรฟ=("Total_Area_SqFt", "sum"),
                )
            )
            duct_size_sum["_sort_size"] = duct_size_sum["Size_Spec"].apply(natural_size_key)
            duct_size_sum = duct_size_sum.sort_values(
                ["System_Type", "Type", "_sort_size"]
            ).drop(columns=["_sort_size"])

            st.dataframe(
                duct_size_sum,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "System_Type": "ระบบลม",
                    "Sub_Type": "รูปทรงท่อลม",
                    "Type": "ประเภทท่อลม",
                    "Size_Spec": "ขนาด (W x H)",
                    "จำนวนท่อน": st.column_config.NumberColumn("จำนวนท่อน", format="%,d"),
                    "ความยาวรวม_ม": st.column_config.NumberColumn("ความยาวรวม (ม.)", format="%,.2f"),
                    "พื้นที่รวม_ตรฟ": st.column_config.NumberColumn("พื้นที่รวม (ตร.ฟ.)", format="%,.2f"),
                },
            )
        else:
            st.info("ไม่มีรายการท่อลม (Ducts) ในตัวกรองปัจจุบัน")

        st.markdown("#### 3. สรุปหน้ากากแอร์และหัวจ่ายลม (Air Terminals)")
        if not terminals_df.empty:
            term_summary = (
                terminals_df.groupby(["System_Type", "Family", "Type", "Size_Spec"], as_index=False)
                .agg(จำนวนรวม_ชุด=("Qty_Count", "sum"))
            )
            term_summary["_sort_size"] = term_summary["Size_Spec"].apply(natural_size_key)
            term_summary = term_summary.sort_values(
                ["System_Type", "Family", "Type", "_sort_size"]
            ).drop(columns=["_sort_size"])

            st.dataframe(
                term_summary,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "System_Type": "ระบบลม",
                    "Size_Spec": "ขนาด (Size)",
                    "จำนวนรวม_ชุด": st.column_config.NumberColumn("จำนวนรวม (ชุด)", format="%,d"),
                },
            )
        else:
            st.info("ไม่มีรายการหน้ากากแอร์ (Air Terminals) ในตัวกรองปัจจุบัน")

    with tab_ee:
        st.markdown("#### 1. สรุปปริมาณท่อร้อยสายไฟฟ้า (Electrical Conduits)")
        if not conduits_df.empty:
            con_sum = (
                conduits_df.groupby(["Sub_Type", "System_Type", "Type", "Size_Spec"], as_index=False)
                .agg(จำนวนท่อน=("Qty_Count", "sum"))
                .sort_values(["Sub_Type", "Type"])
            )
            st.dataframe(
                con_sum,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Sub_Type": "ประเภทท่อ",
                    "System_Type": "ระบบ (Normal/EM)",
                    "Type": "ชนิดท่อและชุดสาย",
                    "Size_Spec": "ขนาดท่อ",
                    "จำนวนท่อน": st.column_config.NumberColumn("จำนวนท่อน", format="%,d"),
                },
            )
        else:
            st.info("ไม่มีรายการท่อร้อยสายไฟฟ้า (Conduits) ในตัวกรองปัจจุบัน")

        st.markdown("#### 2. สรุปปริมาณกล่องพักสายและข้อต่อไฟฟ้า (Conduit Fittings)")
        if not conduit_fit_df.empty:
            cf_sum = (
                conduit_fit_df.groupby(["Sub_Type", "Family", "Type", "Size_Spec"], as_index=False)
                .agg(จำนวนรวม_ชิ้น=("Qty_Count", "sum"))
                .sort_values(["Sub_Type", "จำนวนรวม_ชิ้น"], ascending=[True, False])
            )
            st.dataframe(
                cf_sum,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Sub_Type": "หมวดอุปกรณ์",
                    "Size_Spec": "ขนาด",
                    "จำนวนรวม_ชิ้น": st.column_config.NumberColumn("จำนวนรวม (ชิ้น)", format="%,d"),
                },
            )
        else:
            st.info("ไม่มีรายการฟิตติ้งคอนดูท (Conduit Fittings) ในตัวกรองปัจจุบัน")

    with tab_raw:
        search_kw = st.text_input(
            "ค้นหาในตาราง (ชื่อไฟล์ / Family / Type / ขนาด / System Type):",
            placeholder="เช่น BSP, PVC, Duct_PID, 150 mm, RAGV2",
        ).strip()

        raw_view = df.copy()
        if search_kw:
            mask = (
                raw_view["Source_File"].str.contains(search_kw, case=False, na=False)
                | raw_view["Family"].str.contains(search_kw, case=False, na=False)
                | raw_view["Type"].str.contains(search_kw, case=False, na=False)
                | raw_view["Size_Spec"].str.contains(search_kw, case=False, na=False)
                | raw_view["System_Type"].str.contains(search_kw, case=False, na=False)
                | raw_view["Sub_Type"].str.contains(search_kw, case=False, na=False)
            )
            raw_view = raw_view[mask]

        display_cols = [
            "อาคาร",
            "Source_File",
            "Discipline",
            "Category",
            "Sub_Type",
            "System_Type",
            "Family",
            "Type",
            "Size_Spec",
            "Unit",
            "Qty_Count",
            "Total_Length_m",
            "Total_Area_SqFt",
        ]
        st.dataframe(
            raw_view[display_cols],
            use_container_width=True,
            hide_index=True,
            column_config={
                "Qty_Count": st.column_config.NumberColumn("จำนวน (ชิ้น)", format="%,d"),
                "Total_Length_m": st.column_config.NumberColumn("ความยาว (ม.)", format="%,.2f"),
                "Total_Area_SqFt": st.column_config.NumberColumn("พื้นที่ท่อลม (ตร.ฟ.)", format="%,.2f"),
            },
        )

    # ==========================================================================
    # EXPORT FILTERED CSV
    # ==========================================================================
    st.divider()
    export_cols = [
        "อาคาร",
        "Source_File",
        "Discipline",
        "Category",
        "Sub_Type",
        "System_Class",
        "System_Type",
        "Family",
        "Type",
        "Size_Spec",
        "Unit",
        "Qty_Count",
        "Total_Length_m",
        "Total_Area_SqFt",
    ]
    csv_bytes = df[export_cols].to_csv(index=False).encode("utf-8-sig")
    st.download_button(
        label="⬇️ ดาวน์โหลดข้อมูลที่กรองแล้วเป็นไฟล์ CSV (UTF-8 สำหรับ Excel)",
        data=csv_bytes,
        file_name="MEP_BOQ_Filtered_Report.csv",
        mime="text/csv",
    )


if __name__ == "__main__":
    main()
