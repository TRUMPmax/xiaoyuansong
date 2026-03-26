import math
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pandas as pd
from openpyxl import load_workbook
from openpyxl.chart import LineChart, Reference
from openpyxl.chart.label import DataLabelList


ROLE_PICKUP = "pickup"
ROLE_RIDER = "rider"
ROLE_TRANSPORT = "transport"
DELIVERY_ROLES = {ROLE_PICKUP, ROLE_RIDER}


@dataclass
class PipelineResult:
    rider_punctuality: Path
    district_punctuality: Path
    calculated_schedule: Path
    monthly_summary: Path
    unknown_merchants: Optional[Path]
    unresolved_areas: list[str]


def normalize_text(value):
    if value is None:
        return ""
    return str(value).strip()


def is_number(value):
    if value is None or value == "":
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def to_float_or_none(value):
    if not is_number(value):
        return None
    return float(value)


def normalize_role_name(text):
    mapping = {
        "取餐员": ROLE_PICKUP,
        "骑手": ROLE_RIDER,
        "运输": ROLE_TRANSPORT,
    }
    return mapping.get(normalize_text(text), normalize_text(text))


def clamp(value, min_value, max_value):
    return max(min_value, min(max_value, value))


def parse_datetime_safe(value):
    try:
        return pd.to_datetime(value) if pd.notna(value) else pd.NaT
    except Exception:
        return pd.NaT


def is_duty_period(order_time):
    if pd.isna(order_time):
        return False
    total_minutes = order_time.hour * 60 + order_time.minute
    in_afternoon = 13 * 60 <= total_minutes < 16 * 60
    in_evening = 19 * 60 + 30 <= total_minutes < 20 * 60 + 30
    return in_afternoon or in_evening


def build_gradient_config(row, columns):
    standard_salary = to_float_or_none(row.get("标准薪资"))
    change_step = to_float_or_none(row.get("变化幅度"))
    target_rate = to_float_or_none(row.get("目标准时率")) if "目标准时率" in columns else None
    duty_base_salary = to_float_or_none(row.get("值班薪资")) if "值班薪资" in columns else None
    if standard_salary is None or change_step is None:
        return None
    return {
        "standard_salary": standard_salary,
        "change_step": change_step,
        "target_rate": target_rate,
        "duty_base_salary": duty_base_salary,
    }


def load_gradient_config(path: Path):
    role_config = {}
    area_config = {}
    default_config = None
    xls = pd.ExcelFile(path)

    for sheet_name in xls.sheet_names:
        df = pd.read_excel(path, sheet_name=sheet_name)
        if df.empty:
            continue
        df.columns = df.columns.astype(str).str.strip()
        columns = set(df.columns)
        if not {"标准薪资", "变化幅度"}.issubset(columns):
            continue

        role_col = "岗位" if "岗位" in columns else None
        detail_area_col = "细分区域" if "细分区域" in columns else None
        for _, row in df.iterrows():
            config = build_gradient_config(row, columns)
            if config is None:
                continue
            role_text = normalize_text(row.get(role_col)) if role_col else ""
            role_key = normalize_role_name(role_text) if role_text else ""
            detail_area = normalize_text(row.get(detail_area_col)) if detail_area_col else ""

            if detail_area:
                area_config[(role_key, detail_area)] = config
                if not role_key:
                    area_config[("", detail_area)] = config
            elif role_key:
                role_config[role_key] = config
            else:
                default_config = config

    if default_config is None:
        if ROLE_RIDER in role_config:
            default_config = role_config[ROLE_RIDER]
        elif role_config:
            default_config = next(iter(role_config.values()))
        elif area_config:
            default_config = next(iter(area_config.values()))

    return role_config, area_config, default_config


def row_values(ws, row_idx, max_cols=None):
    max_cols = max_cols or ws.max_column
    return [normalize_text(ws.cell(row=row_idx, column=col_idx).value) for col_idx in range(1, max_cols + 1)]


def is_section_header_row(ws, row_idx):
    values = set(row_values(ws, row_idx, max_cols=max(12, ws.max_column)))
    return "姓名" in values and "总计" in values


def detect_section_columns(ws, header_row_idx):
    column_map = {
        "header_row": header_row_idx,
        "name": None,
        "detail_area": None,
        "level": None,
        "rate": None,
        "target_rate": None,
        "base_salary": None,
        "duty": None,
        "duty_rate": None,
        "duty_salary": None,
        "remark": None,
        "total": None,
    }
    for col_idx in range(1, ws.max_column + 1):
        text = normalize_text(ws.cell(row=header_row_idx, column=col_idx).value)
        if text == "姓名":
            column_map["name"] = col_idx
        elif text == "细分区域":
            column_map["detail_area"] = col_idx
        elif text == "级别":
            column_map["level"] = col_idx
        elif text == "目标准时率":
            column_map["target_rate"] = col_idx
        elif text == "准时率":
            column_map["rate"] = col_idx
        elif text in {"准时率薪资", "薪资"}:
            column_map["base_salary"] = col_idx
        elif text == "值班":
            column_map["duty"] = col_idx
        elif text == "值班准时率":
            column_map["duty_rate"] = col_idx
        elif text == "值班薪资":
            column_map["duty_salary"] = col_idx
        elif text == "备注":
            column_map["remark"] = col_idx
        elif text == "总计":
            column_map["total"] = col_idx
    return column_map


def calc_star_by_target(rate_value, target_rate, step=0.02, max_delta_steps=2):
    if rate_value is None or target_rate is None:
        return 3
    rate = float(rate_value)
    target = float(target_rate)
    if not math.isfinite(rate) or not math.isfinite(target):
        return 3
    delta_steps = math.floor((rate - target) / float(step) + 1e-12)
    delta_steps = clamp(int(delta_steps), -int(max_delta_steps), int(max_delta_steps))
    return 3 + delta_steps


def star_text(star):
    mapping = {1: "一星", 2: "二星", 3: "三星", 4: "四星", 5: "五星"}
    return mapping.get(int(star), "三星")


def calc_graded_salary_by_star(standard_salary, change_step, star):
    delta = clamp(int(star) - 3, -2, 2)
    return float(standard_salary) + float(delta) * float(change_step)


def clear_cells(*cells):
    for cell in cells:
        if cell is not None:
            cell.value = None


def get_merged_parent_value(ws, row_idx, col_idx):
    for merged_range in ws.merged_cells.ranges:
        if merged_range.min_row <= row_idx <= merged_range.max_row and merged_range.min_col <= col_idx <= merged_range.max_col:
            if row_idx == merged_range.min_row and col_idx == merged_range.min_col:
                return None
            return ws.cell(row=merged_range.min_row, column=merged_range.min_col).value
    return None


def get_area_config(role_config, area_config, default_config, role_key, detail_area):
    return (
        area_config.get((role_key, detail_area))
        or area_config.get(("", detail_area))
        or role_config.get(role_key)
        or default_config
    )


def build_rate_maps(rider_file: Path, district_file: Path):
    df_rider = pd.read_csv(rider_file)
    for col in ["骑手姓名", "准时率", "值班准时率"]:
        if col not in df_rider.columns:
            df_rider[col] = pd.NA
    df_rider["骑手姓名"] = df_rider["骑手姓名"].astype(str).str.strip()
    rider_rate_map = dict(zip(df_rider["骑手姓名"], df_rider["准时率"]))
    rider_duty_rate_map = dict(zip(df_rider["骑手姓名"], df_rider["值班准时率"]))

    df_district = pd.read_excel(district_file)
    if {"商圈", "准时率"}.issubset(df_district.columns):
        district_map = dict(zip(df_district["商圈"].astype(str).str.strip(), df_district["准时率"]))
    else:
        district_map = {}
    return rider_rate_map, rider_duty_rate_map, district_map


def resolve_pickup_rates(current_region, detail_area, name, rider_rate_map, rider_duty_rate_map, district_map):
    district_rate = to_float_or_none(district_map.get(detail_area))
    if current_region == "校外":
        return district_rate, district_rate
    rate_value = to_float_or_none(rider_rate_map.get(name))
    if rate_value is None:
        rate_value = district_rate
    duty_rate_value = to_float_or_none(rider_duty_rate_map.get(name))
    return rate_value, duty_rate_value


def process_delivery_row(
    row_idx,
    ws,
    current_mode,
    current_region,
    current_columns,
    current_detail_area,
    rider_rate_map,
    rider_duty_rate_map,
    district_map,
    role_config,
    area_config,
    default_config,
    unresolved_areas,
):
    name_col = current_columns["name"]
    detail_area_col = current_columns["detail_area"]
    level_col = current_columns["level"]
    rate_col = current_columns["rate"]
    target_rate_col = current_columns["target_rate"]
    base_salary_col = current_columns["base_salary"]
    duty_col = current_columns["duty"]
    duty_rate_col = current_columns["duty_rate"]
    duty_salary_col = current_columns["duty_salary"]
    remark_col = current_columns["remark"]
    total_col = current_columns["total"]

    cell_name = ws.cell(row=row_idx, column=name_col) if name_col else None
    cell_detail_area = ws.cell(row=row_idx, column=detail_area_col) if detail_area_col else None
    cell_level = ws.cell(row=row_idx, column=level_col) if level_col else None
    cell_rate = ws.cell(row=row_idx, column=rate_col) if rate_col else None
    cell_target_rate = ws.cell(row=row_idx, column=target_rate_col) if target_rate_col else None
    cell_base_salary = ws.cell(row=row_idx, column=base_salary_col) if base_salary_col else None
    cell_duty = ws.cell(row=row_idx, column=duty_col) if duty_col else None
    cell_duty_rate = ws.cell(row=row_idx, column=duty_rate_col) if duty_rate_col else None
    cell_duty_salary = ws.cell(row=row_idx, column=duty_salary_col) if duty_salary_col else None
    cell_remark = ws.cell(row=row_idx, column=remark_col) if remark_col else None
    cell_total = ws.cell(row=row_idx, column=total_col) if total_col else None

    name = normalize_text(cell_name.value if cell_name is not None else None)
    raw_detail_area = normalize_text(cell_detail_area.value if cell_detail_area is not None else None)
    merged_detail_area = normalize_text(get_merged_parent_value(ws, row_idx, detail_area_col)) if cell_detail_area else ""

    if raw_detail_area and raw_detail_area != "细分区域":
        detail_area = raw_detail_area
        current_detail_area = raw_detail_area
    elif merged_detail_area and merged_detail_area != "细分区域":
        detail_area = merged_detail_area
        current_detail_area = merged_detail_area
    else:
        detail_area = ""
        current_detail_area = ""

    if name in {"", "姓名"}:
        return current_detail_area

    if not detail_area:
        clear_cells(cell_level, cell_rate, cell_target_rate, cell_base_salary, cell_duty_rate, cell_duty_salary, cell_total)
        return current_detail_area

    config = get_area_config(role_config, area_config, default_config, current_mode, detail_area)
    if config is None:
        unresolved_areas.add(f"{current_mode}:{detail_area}")
        if current_mode == ROLE_PICKUP:
            rate_value, _ = resolve_pickup_rates(
                current_region=current_region,
                detail_area=detail_area,
                name=name,
                rider_rate_map=rider_rate_map,
                rider_duty_rate_map=rider_duty_rate_map,
                district_map=district_map,
            )
        else:
            rate_value = to_float_or_none(rider_rate_map.get(name))
        if cell_rate is not None:
            cell_rate.value = rate_value
        clear_cells(cell_level, cell_target_rate, cell_base_salary, cell_duty_rate, cell_duty_salary, cell_total)
        return current_detail_area

    standard_salary = config["standard_salary"]
    change_step = config["change_step"]
    target_rate = config.get("target_rate")

    if current_mode == ROLE_PICKUP:
        rate_value, duty_rate_value = resolve_pickup_rates(
            current_region=current_region,
            detail_area=detail_area,
            name=name,
            rider_rate_map=rider_rate_map,
            rider_duty_rate_map=rider_duty_rate_map,
            district_map=district_map,
        )
    else:
        rate_value = to_float_or_none(rider_rate_map.get(name))
        duty_rate_value = to_float_or_none(rider_duty_rate_map.get(name))

    duty_base = to_float_or_none(cell_duty.value if cell_duty is not None else None)
    has_duty_assignment = duty_base is not None and duty_base > 0

    if cell_rate is not None:
        cell_rate.value = rate_value
    if cell_target_rate is not None:
        cell_target_rate.value = target_rate
    if cell_duty_rate is not None:
        cell_duty_rate.value = duty_rate_value if has_duty_assignment else None

    star = calc_star_by_target(rate_value, target_rate, step=0.02, max_delta_steps=2)
    if cell_level is not None:
        cell_level.value = star_text(star)

    graded_salary = calc_graded_salary_by_star(standard_salary, change_step, star)
    if duty_base is None:
        duty_base = config.get("duty_base_salary")

    duty_salary = 0.0
    if duty_base is not None and duty_rate_value is not None and has_duty_assignment:
        duty_salary = float(duty_base) * float(duty_rate_value)

    remark = float(cell_remark.value) if cell_remark is not None and is_number(cell_remark.value) else 0.0
    total = graded_salary + duty_salary + remark

    if cell_base_salary is not None:
        cell_base_salary.value = round(graded_salary, 2)
    if cell_duty_salary is not None:
        cell_duty_salary.value = round(duty_salary, 2) if has_duty_assignment else None
    if cell_total is not None:
        cell_total.value = round(total, 2)
    return current_detail_area


def process_regular_row(row_idx, ws, current_columns):
    name_col = current_columns["name"]
    base_salary_col = current_columns["base_salary"]
    duty_salary_col = current_columns["duty_salary"]
    remark_col = current_columns["remark"]
    total_col = current_columns["total"]

    cell_name = ws.cell(row=row_idx, column=name_col) if name_col else None
    name = normalize_text(cell_name.value if cell_name is not None else None)
    if name in {"", "姓名"}:
        return

    cell_base_salary = ws.cell(row=row_idx, column=base_salary_col) if base_salary_col else None
    cell_duty_salary = ws.cell(row=row_idx, column=duty_salary_col) if duty_salary_col else None
    cell_remark = ws.cell(row=row_idx, column=remark_col) if remark_col else None
    cell_total = ws.cell(row=row_idx, column=total_col) if total_col else None
    if cell_total is None:
        return

    base_salary_value = float(cell_base_salary.value) if cell_base_salary is not None and is_number(cell_base_salary.value) else 0.0
    duty_salary_value = float(cell_duty_salary.value) if cell_duty_salary is not None and is_number(cell_duty_salary.value) else 0.0
    remark_value = float(cell_remark.value) if cell_remark is not None and is_number(cell_remark.value) else 0.0

    if base_salary_value != 0.0 or duty_salary_value != 0.0 or remark_value != 0.0:
        cell_total.value = round(base_salary_value + duty_salary_value + remark_value, 2)
    else:
        cell_total.value = None


def calculate_punctuality(
    ele_orders_file: Path,
    meituan_orders_file: Path,
    ele_merchants_file: Path,
    meituan_merchants_file: Path,
    output_dir: Path,
    date_prefix: str,
):
    output_dir.mkdir(parents=True, exist_ok=True)
    required_merchant_cols = ["商家ID", "商圈"]

    df_ele_merchants = pd.read_excel(ele_merchants_file)
    df_ele_merchants.columns = df_ele_merchants.columns.str.strip()
    for col in required_merchant_cols:
        if col not in df_ele_merchants.columns:
            raise KeyError(f"饿商家分区文件缺少必要列: {col}")
    ele_merchant_to_district = dict(zip(df_ele_merchants["商家ID"], df_ele_merchants["商圈"]))

    df_meituan_merchants = pd.read_excel(meituan_merchants_file)
    df_meituan_merchants.columns = df_meituan_merchants.columns.str.strip()
    for col in required_merchant_cols:
        if col not in df_meituan_merchants.columns:
            raise KeyError(f"美商家分区文件缺少必要列: {col}")
    meituan_merchant_to_district = dict(zip(df_meituan_merchants["商家ID"], df_meituan_merchants.get("商圈")))

    merchant_to_district_map = {}
    merchant_to_district_map.update(ele_merchant_to_district)
    merchant_to_district_map.update(meituan_merchant_to_district)

    df_ele = pd.read_excel(ele_orders_file)
    df_ele.columns = df_ele.columns.str.strip()
    ele_order_col = "订单号"
    ele_rider_col = "骑手名称"
    ele_time_status_col = "是否超平台期望时间"
    ele_merchant_id_col = "平台商家id"
    ele_merchant_name_col = "平台商家名称"
    ele_order_time_candidates = ["用户下单时间", "下单时间", "运单创建时间"]
    ele_order_time_col = next((c for c in ele_order_time_candidates if c in df_ele.columns), None)
    if ele_order_time_col is None:
        raise KeyError(f"饿了么订单文件缺少下单时间列，候选列: {ele_order_time_candidates}")

    required_ele_cols = [
        ele_order_col,
        ele_rider_col,
        ele_time_status_col,
        ele_merchant_id_col,
        ele_merchant_name_col,
        ele_order_time_col,
    ]
    missing_ele_cols = [col for col in required_ele_cols if col not in df_ele.columns]
    if missing_ele_cols:
        raise KeyError(f"饿了么订单文件缺少必要列: {missing_ele_cols}")

    df_ele_valid = df_ele[df_ele[ele_rider_col].notna() & (df_ele[ele_rider_col] != "")].copy()
    df_ele_valid["准时"] = df_ele_valid[ele_time_status_col].astype(str).str.strip().str.lower().isin(["否", "false"])
    df_ele_valid["下单时间"] = pd.to_datetime(df_ele_valid[ele_order_time_col], errors="coerce")
    df_ele_valid["值班时段"] = df_ele_valid["下单时间"].apply(is_duty_period)

    unknown_ele_merchant_ids = df_ele_valid[ele_merchant_id_col].map(lambda x: x not in ele_merchant_to_district)
    unknown_ele_merchants = df_ele_valid[unknown_ele_merchant_ids][[ele_merchant_id_col, ele_merchant_name_col]].drop_duplicates()
    unknown_ele_merchants["平台"] = "饿了么"
    unknown_ele_merchants.rename(columns={ele_merchant_id_col: "商家ID", ele_merchant_name_col: "商家名"}, inplace=True)
    unknown_ele_merchants.reset_index(drop=True, inplace=True)
    df_ele_valid["商圈"] = df_ele_valid[ele_merchant_id_col].map(merchant_to_district_map).fillna("未知商圈")

    df_meituan = pd.read_excel(meituan_orders_file)
    df_meituan.columns = df_meituan.columns.str.strip()
    mt_order_col = "订单号"
    mt_expected_time_col = "期望送达时间"
    mt_deliver_time_col = "送达时间"
    mt_order_time_col = "下单时间"
    mt_merchant_id_col = "商家ID"
    mt_merchant_name_col = "商家名"
    mt_riders_cols = ["经手骑手1", "经手骑手2", "经手骑手3", "经手骑手4", "经手骑手5"]
    required_cols_mt = [
        mt_order_col,
        mt_expected_time_col,
        mt_deliver_time_col,
        mt_order_time_col,
        mt_merchant_id_col,
        mt_merchant_name_col,
        *mt_riders_cols,
    ]
    missing_cols_mt = [col for col in required_cols_mt if col not in df_meituan.columns]
    if missing_cols_mt:
        raise KeyError(f"美团订单文件缺少必要列: {missing_cols_mt}")

    expanded_data = []
    unknown_meituan_merchants_list = []
    for _, row in df_meituan.iterrows():
        order_no = row.get(mt_order_col)
        expected_time = parse_datetime_safe(row.get(mt_expected_time_col))
        deliver_time = parse_datetime_safe(row.get(mt_deliver_time_col))
        order_time = parse_datetime_safe(row.get(mt_order_time_col))
        merchant_id = row.get(mt_merchant_id_col)
        merchant_name = row.get(mt_merchant_name_col)
        is_on_time = pd.notna(deliver_time) and pd.notna(expected_time) and deliver_time <= expected_time
        duty_flag = is_duty_period(order_time)
        district = merchant_to_district_map.get(merchant_id, "未知商圈")

        if pd.notna(merchant_id) and merchant_id not in meituan_merchant_to_district:
            unknown_meituan_merchants_list.append({"商家ID": merchant_id, "商家名": merchant_name, "平台": "美团"})

        for rider_col in mt_riders_cols:
            rider_name = row.get(rider_col)
            if pd.notna(rider_name) and rider_name != "":
                expanded_data.append(
                    {
                        "订单号": order_no,
                        "骑手名称": str(rider_name),
                        "准时": bool(is_on_time),
                        "商圈": district,
                        "下单时间": order_time,
                        "值班时段": duty_flag,
                    }
                )

    df_meituan_expanded = pd.DataFrame(expanded_data)
    if df_meituan_expanded.empty:
        df_meituan_expanded = pd.DataFrame(columns=["订单号", "骑手名称", "准时", "商圈", "下单时间", "值班时段"])

    unknown_meituan_merchants = pd.DataFrame(unknown_meituan_merchants_list)
    all_unknown_merchants = pd.concat([unknown_ele_merchants, unknown_meituan_merchants], ignore_index=True).drop_duplicates()

    combined_df = pd.concat(
        [
            df_ele_valid[["订单号", "骑手名称", "准时", "商圈", "下单时间", "值班时段"]],
            df_meituan_expanded[["订单号", "骑手名称", "准时", "商圈", "下单时间", "值班时段"]],
        ],
        ignore_index=True,
    )

    if combined_df.empty:
        result_df_rider = pd.DataFrame(
            columns=[
                "骑手姓名",
                "配送订单总数",
                "非值班订单总数",
                "非值班准时送达订单数量",
                "准时率",
                "值班订单总数",
                "值班准时送达订单数量",
                "值班准时率",
                "全天准时送达订单数量",
                "全天准时率",
            ]
        )
        result_df_district = pd.DataFrame(columns=["商圈", "今日订单总数", "配送订单总数", "准时送达订单数量", "准时率"])
    else:
        all_day_stats = combined_df.groupby("骑手名称", dropna=False).agg(
            配送订单总数=("订单号", "size"),
            全天准时送达订单数量=("准时", "sum"),
        ).reset_index()
        all_day_stats["全天准时送达订单数量"] = all_day_stats["全天准时送达订单数量"].astype(int)
        all_day_stats["全天准时率"] = all_day_stats.apply(
            lambda row: round(row["全天准时送达订单数量"] / row["配送订单总数"], 4) if row["配送订单总数"] > 0 else None,
            axis=1,
        )

        non_duty_df = combined_df[~combined_df["值班时段"]]
        non_duty_stats = non_duty_df.groupby("骑手名称", dropna=False).agg(
            非值班订单总数=("订单号", "size"),
            非值班准时送达订单数量=("准时", "sum"),
        ).reset_index()
        if not non_duty_stats.empty:
            non_duty_stats["非值班准时送达订单数量"] = non_duty_stats["非值班准时送达订单数量"].astype(int)
        non_duty_stats["准时率"] = non_duty_stats.apply(
            lambda row: round(row["非值班准时送达订单数量"] / row["非值班订单总数"], 4) if row["非值班订单总数"] > 0 else None,
            axis=1,
        )

        duty_df = combined_df[combined_df["值班时段"]]
        duty_stats = duty_df.groupby("骑手名称", dropna=False).agg(
            值班订单总数=("订单号", "size"),
            值班准时送达订单数量=("准时", "sum"),
        ).reset_index()
        if not duty_stats.empty:
            duty_stats["值班准时送达订单数量"] = duty_stats["值班准时送达订单数量"].astype(int)
        duty_stats["值班准时率"] = duty_stats.apply(
            lambda row: round(row["值班准时送达订单数量"] / row["值班订单总数"], 4) if row["值班订单总数"] > 0 else None,
            axis=1,
        )

        rider_stats = all_day_stats.merge(non_duty_stats, on="骑手名称", how="left").merge(duty_stats, on="骑手名称", how="left")
        for col in ["非值班订单总数", "非值班准时送达订单数量", "值班订单总数", "值班准时送达订单数量"]:
            if col not in rider_stats.columns:
                rider_stats[col] = 0
            rider_stats[col] = rider_stats[col].fillna(0).astype(int)

        rider_stats.rename(columns={"骑手名称": "骑手姓名"}, inplace=True)
        rider_cols = [
            "骑手姓名",
            "配送订单总数",
            "非值班订单总数",
            "非值班准时送达订单数量",
            "准时率",
            "值班订单总数",
            "值班准时送达订单数量",
            "值班准时率",
            "全天准时送达订单数量",
            "全天准时率",
        ]
        result_df_rider = rider_stats[rider_cols].sort_values(by="骑手姓名").reset_index(drop=True)

        district_stats = combined_df.groupby("商圈", dropna=False).agg(
            配送订单总数=("订单号", "size"),
            准时送达订单数量=("准时", "sum"),
        ).reset_index()
        district_stats["今日订单总数"] = district_stats["配送订单总数"]
        district_stats["准时送达订单数量"] = district_stats["准时送达订单数量"].astype(int)
        district_stats["准时率"] = district_stats.apply(
            lambda row: round(row["准时送达订单数量"] / row["配送订单总数"], 4) if row["配送订单总数"] > 0 else 0,
            axis=1,
        )
        result_df_district = district_stats[["商圈", "今日订单总数", "配送订单总数", "准时送达订单数量", "准时率"]].sort_values(by="商圈").reset_index(drop=True)

    rider_output = output_dir / f"{date_prefix}骑手准时率.csv"
    district_output = output_dir / f"{date_prefix}商圈准时率.xlsx"
    result_df_rider.to_csv(rider_output, index=False, encoding="utf-8-sig")
    with pd.ExcelWriter(district_output, engine="openpyxl") as writer:
        result_df_district.to_excel(writer, sheet_name="商圈准时率", index=False)

    maintenance_output = None
    if not all_unknown_merchants.empty:
        maintenance_output = output_dir / f"{date_prefix}商家ID维护表.xlsx"
        with pd.ExcelWriter(maintenance_output, engine="openpyxl") as writer:
            all_unknown_merchants.to_excel(writer, sheet_name="待维护商家", index=False)
    return rider_output, district_output, maintenance_output


def process_salary_file(
    date_prefix: str,
    salary_file: Path,
    rider_file: Path,
    district_file: Path,
    gradient_file: Path,
    output_dir: Path,
):
    role_config, area_config, default_config = load_gradient_config(gradient_file)
    if not (role_config or area_config or default_config):
        raise ValueError(f"梯度表 {gradient_file} 未读取到有效配置。")

    rider_rate_map, rider_duty_rate_map, district_map = build_rate_maps(rider_file, district_file)
    wb = load_workbook(salary_file)
    ws = wb.active

    current_mode = None
    current_region = ""
    current_columns = None
    current_detail_area = ""
    unresolved_areas = set()
    safe_keywords = {"", "区域", "校内", "校外", "NaN", "nan", "None"}

    for row_idx in range(1, ws.max_row + 1):
        raw_role_text = normalize_text(ws.cell(row=row_idx, column=1).value)
        merged_role_text = normalize_text(get_merged_parent_value(ws, row_idx, 1))
        role_text = raw_role_text or merged_role_text

        if role_text == "取餐员":
            current_mode = ROLE_PICKUP
            current_region = ""
            current_columns = None
            current_detail_area = ""
        elif role_text == "骑手":
            current_mode = ROLE_RIDER
            current_region = ""
            current_columns = None
            current_detail_area = ""
        elif role_text == "运输":
            current_mode = ROLE_TRANSPORT
            current_region = ""
            current_columns = None
            current_detail_area = ""
        elif role_text not in safe_keywords and not is_section_header_row(ws, row_idx):
            current_mode = None
            current_region = ""
            current_columns = None
            current_detail_area = ""

        if is_section_header_row(ws, row_idx):
            current_columns = detect_section_columns(ws, row_idx)
            current_region = ""
            current_detail_area = ""
            continue
        if current_columns is None:
            continue

        if role_text in {"校内", "校外"}:
            current_region = role_text

        if current_mode in DELIVERY_ROLES:
            current_detail_area = process_delivery_row(
                row_idx=row_idx,
                ws=ws,
                current_mode=current_mode,
                current_region=current_region,
                current_columns=current_columns,
                current_detail_area=current_detail_area,
                rider_rate_map=rider_rate_map,
                rider_duty_rate_map=rider_duty_rate_map,
                district_map=district_map,
                role_config=role_config,
                area_config=area_config,
                default_config=default_config,
                unresolved_areas=unresolved_areas,
            )
        else:
            process_regular_row(row_idx=row_idx, ws=ws, current_columns=current_columns)

    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{date_prefix}排班薪资表_已计算.xlsx"
    wb.save(output_path)
    return output_path, sorted(unresolved_areas)


def is_summary_section_header(row_values):
    labels = {normalize_text(value) for value in row_values}
    return "姓名" in labels and "总计" in labels


def extract_daily_salary(file_path: Path):
    wb = load_workbook(file_path, data_only=True)
    ws = wb.active
    current_name_col = None
    current_total_col = None
    rows = []

    for row in ws.iter_rows(values_only=True):
        values = list(row)
        if is_summary_section_header(values):
            current_name_col = next((idx for idx, value in enumerate(values) if normalize_text(value) == "姓名"), None)
            current_total_col = next((idx for idx, value in enumerate(values) if normalize_text(value) == "总计"), None)
            continue
        if current_name_col is None or current_total_col is None:
            continue
        if current_name_col >= len(values) or current_total_col >= len(values):
            continue
        name = normalize_text(values[current_name_col])
        total = values[current_total_col]
        if name in {"", "姓名"}:
            continue
        total_value = pd.to_numeric(pd.Series([total]), errors="coerce").iloc[0]
        if pd.isna(total_value):
            continue
        rows.append({"姓名": name, "总计": float(total_value)})

    if not rows:
        return pd.DataFrame(columns=["姓名", "总计"])
    daily_df = pd.DataFrame(rows)
    return daily_df.groupby("姓名", as_index=False)["总计"].sum()


def generate_monthly_report(month_folder: Path, output_filename: Optional[str] = None) -> Path:
    files = sorted(month_folder.glob("*.xlsx"))
    files = [file_path for file_path in files if "薪资汇总" not in file_path.name]
    if not files:
        raise ValueError(f"{month_folder} 没有可汇总的日表文件。")

    summary_df = pd.DataFrame(columns=["姓名"])
    daily_sheets = {}
    for file_path in files:
        filename = file_path.name
        date_prefix = filename[:8]
        if not date_prefix.isdigit():
            continue
        short_date = date_prefix[4:8]
        salary_col = f"{short_date}薪资"
        daily_data = extract_daily_salary(file_path)
        if daily_data.empty:
            continue
        daily_data = daily_data.rename(columns={"总计": salary_col})
        if summary_df.empty:
            summary_df = daily_data
        else:
            summary_df = pd.merge(summary_df, daily_data, on="姓名", how="outer")
        daily_sheets[short_date] = pd.read_excel(file_path, header=None)

    salary_cols = sorted([column for column in summary_df.columns if column.endswith("薪资")])
    if not salary_cols:
        raise ValueError(f"{month_folder} 未提取到有效薪资数据。")

    summary_df["月薪"] = summary_df[salary_cols].sum(axis=1, min_count=1)
    summary_df = summary_df.sort_values(by="姓名", kind="stable").reset_index(drop=True)
    daily_totals = summary_df[salary_cols].sum()
    cost_df = pd.DataFrame({"日期": [column.replace("薪资", "") for column in daily_totals.index], "单日发放总薪资": daily_totals.values})

    if output_filename is None:
        output_filename = f"{month_folder.name.replace('排班表', '')}薪资汇总.xlsx"
    output_path = month_folder / output_filename

    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        summary_df[["姓名", "月薪"] + salary_cols].to_excel(writer, sheet_name="月度汇总", index=False)
        cost_df.to_excel(writer, sheet_name="成本折线图", index=False)

        ws_chart = writer.sheets["成本折线图"]
        chart = LineChart()
        chart.title = "每日薪资发放成本趋势"
        chart.y_axis.title = "总金额(元)"
        chart.x_axis.title = "日期"
        chart.height = 10
        chart.width = 20
        data = Reference(ws_chart, min_col=2, min_row=1, max_row=len(cost_df) + 1)
        cats = Reference(ws_chart, min_col=1, min_row=2, max_row=len(cost_df) + 1)
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        chart.dataLabels = DataLabelList()
        chart.dataLabels.showVal = False
        chart.dataLabels.showCatName = False
        chart.dataLabels.showSerName = False
        ws_chart.add_chart(chart, "D2")

        for date_key, df_day in daily_sheets.items():
            df_day.to_excel(writer, sheet_name=date_key, index=False, header=False)
    return output_path


def month_folder_name(date_prefix: str) -> str:
    return f"{date_prefix[2:4]}年{date_prefix[4:6]}月排班表"


def monthly_summary_filename(date_prefix: str) -> str:
    return f"{date_prefix[2:4]}年{date_prefix[4:6]}月薪资汇总.xlsx"


def run_pipeline(
    date_prefix: str,
    ele_orders_file: Path,
    meituan_orders_file: Path,
    salary_file: Path,
    ele_merchants_file: Path,
    meituan_merchants_file: Path,
    gradient_file: Path,
    output_dir: Path,
    monthly_dir: Path,
) -> PipelineResult:
    output_dir.mkdir(parents=True, exist_ok=True)
    monthly_dir.mkdir(parents=True, exist_ok=True)

    rider_output, district_output, maintenance_output = calculate_punctuality(
        ele_orders_file=ele_orders_file,
        meituan_orders_file=meituan_orders_file,
        ele_merchants_file=ele_merchants_file,
        meituan_merchants_file=meituan_merchants_file,
        output_dir=output_dir,
        date_prefix=date_prefix,
    )
    salary_output, unresolved_areas = process_salary_file(
        date_prefix=date_prefix,
        salary_file=salary_file,
        rider_file=rider_output,
        district_file=district_output,
        gradient_file=gradient_file,
        output_dir=output_dir,
    )
    monthly_daily_output = monthly_dir / salary_output.name
    shutil.copy2(salary_output, monthly_daily_output)
    monthly_summary = generate_monthly_report(monthly_dir, monthly_summary_filename(date_prefix))
    return PipelineResult(
        rider_punctuality=rider_output,
        district_punctuality=district_output,
        calculated_schedule=salary_output,
        monthly_summary=monthly_summary,
        unknown_merchants=maintenance_output,
        unresolved_areas=unresolved_areas,
    )
