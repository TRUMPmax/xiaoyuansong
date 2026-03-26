import glob
import math
import os

import pandas as pd
from openpyxl import load_workbook


ROOT_DIR = "."
ARCHIVE_DIR = "历史原始文件备份"
ROLE_PICKUP = "pickup"
ROLE_RIDER = "rider"
ROLE_TRANSPORT = "transport"
DELIVERY_ROLES = {ROLE_PICKUP, ROLE_RIDER}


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


def normalize_text(value):
    if value is None:
        return ""
    return str(value).strip()


def normalize_role_name(text):
    mapping = {
        "取餐员": ROLE_PICKUP,
        "骑手": ROLE_RIDER,
        "运输": ROLE_TRANSPORT,
    }
    return mapping.get(normalize_text(text), normalize_text(text))


def clamp(value, min_value, max_value):
    return max(min_value, min(max_value, value))


def find_first_file(patterns, preferred_dirs=None):
    preferred_dirs = preferred_dirs or [ROOT_DIR]
    for base_dir in preferred_dirs:
        for pattern in patterns:
            matches = sorted(glob.glob(os.path.join(base_dir, pattern)))
            if matches:
                return matches[0]
    return None


def find_gradient_file():
    return find_first_file(
        ["*骑手薪资梯度表*.xlsx", "*薪资梯度表*.xlsx", "*梯度表*.xlsx"],
        preferred_dirs=[ROOT_DIR],
    )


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


def load_gradient_config(path):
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
        elif text == "准时率薪资" or text == "薪资":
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
    mapping = {
        1: "一星",
        2: "二星",
        3: "三星",
        4: "四星",
        5: "五星",
    }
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


def get_date_prefixes():
    return sorted({name[:8] for name in os.listdir(ROOT_DIR) if len(name) >= 8 and name[:8].isdigit()})


def build_rate_maps(rider_file, district_file):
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
    merged_detail_area = None
    if cell_detail_area is not None:
        merged_detail_area = normalize_text(get_merged_parent_value(ws, row_idx, detail_area_col))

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


def process_one_salary_file(date_prefix, salary_file, rider_file, district_file, role_config, area_config, default_config):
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

    year_short = date_prefix[2:4]
    month = date_prefix[4:6]
    folder_name = f"{year_short}年{month}月排班表"
    os.makedirs(folder_name, exist_ok=True)

    output_filename = f"{date_prefix}排班薪资表_已计算.xlsx"
    output_path = os.path.join(folder_name, output_filename)
    wb.save(output_path)
    print(f"处理完毕，文件已保存至: {output_path}")

    if unresolved_areas:
        print("以下细分区域未在梯度表中找到配置：")
        for area in sorted(unresolved_areas):
            print(f"  - {area}")


def process_salary_automation():
    gradient_file = find_gradient_file()
    if not gradient_file:
        print("错误：未找到“骑手薪资梯度表.xlsx”，无法自动注入薪资。")
        return

    role_config, area_config, default_config = load_gradient_config(gradient_file)
    if not (role_config or area_config or default_config):
        print(f"错误：梯度表 {gradient_file} 未读取到有效配置。")
        return

    prefixes = get_date_prefixes()
    if not prefixes:
        print("未发现以 8 位日期开头的表格文件。")
        return

    for date_prefix in prefixes:
        salary_file = find_first_file(
            [f"{date_prefix}*排班薪资表*.xlsx", f"{date_prefix}*薪资表*.xlsx"],
            preferred_dirs=[ROOT_DIR, ARCHIVE_DIR],
        )
        rider_file = find_first_file(
            [f"{date_prefix}*骑手准时率*.csv"],
            preferred_dirs=[ROOT_DIR, ARCHIVE_DIR],
        )
        district_file = find_first_file(
            [f"{date_prefix}*商圈准时率*.xlsx"],
            preferred_dirs=[ROOT_DIR, ARCHIVE_DIR],
        )

        if not (salary_file and rider_file and district_file):
            continue

        print(f"正在处理日期: {date_prefix} ...")
        try:
            process_one_salary_file(
                date_prefix=date_prefix,
                salary_file=salary_file,
                rider_file=rider_file,
                district_file=district_file,
                role_config=role_config,
                area_config=area_config,
                default_config=default_config,
            )
        except Exception as exc:
            print(f"处理 {date_prefix} 时出错，已跳过: {exc}")


if __name__ == "__main__":
    process_salary_automation()
