import glob
import os

import pandas as pd
from openpyxl import load_workbook
from openpyxl.chart import LineChart, Reference
from openpyxl.chart.label import DataLabelList


def normalize_text(value):
    if value is None:
        return ""
    return str(value).strip()


def is_section_header(row_values):
    labels = {normalize_text(value) for value in row_values}
    return "姓名" in labels and "总计" in labels


def extract_daily_salary(file_path):
    wb = load_workbook(file_path, data_only=True)
    ws = wb.active

    current_name_col = None
    current_total_col = None
    rows = []

    for row in ws.iter_rows(values_only=True):
        values = list(row)
        if is_section_header(values):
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


def generate_monthly_report():
    folders = sorted(glob.glob("*年*月排班表"))
    if not folders:
        print("未发现月度排班文件夹。")
        return

    for folder_path in folders:
        print(f"正在处理文件夹: {folder_path} ...")

        files = sorted(glob.glob(os.path.join(folder_path, "*.xlsx")))
        files = [file_path for file_path in files if "薪资汇总" not in os.path.basename(file_path)]
        if not files:
            print(f"  {folder_path} 为空，跳过。")
            continue

        summary_df = pd.DataFrame(columns=["姓名"])
        daily_sheets = {}

        for file_path in files:
            filename = os.path.basename(file_path)
            date_prefix = filename[:8]
            if not date_prefix.isdigit():
                continue

            short_date = date_prefix[4:8]
            salary_col = f"{short_date}薪资"
            print(f"  读取: {filename} -> 列名: {salary_col}")

            try:
                daily_data = extract_daily_salary(file_path)
                if daily_data.empty:
                    continue

                daily_data = daily_data.rename(columns={"总计": salary_col})
                if summary_df.empty:
                    summary_df = daily_data
                else:
                    summary_df = pd.merge(summary_df, daily_data, on="姓名", how="outer")

                daily_sheets[short_date] = pd.read_excel(file_path, header=None)
            except Exception as exc:
                print(f"  读取文件 {filename} 出错: {exc}")

        salary_cols = sorted([column for column in summary_df.columns if column.endswith("薪资")])
        if not salary_cols:
            print(f"  {folder_path} 未提取到有效薪资数据，跳过。")
            continue

        summary_df["月薪"] = summary_df[salary_cols].sum(axis=1, min_count=1)
        summary_df = summary_df.sort_values(by="姓名", kind="stable").reset_index(drop=True)

        daily_totals = summary_df[salary_cols].sum()
        cost_df = pd.DataFrame(
            {
                "日期": [column.replace("薪资", "") for column in daily_totals.index],
                "单日发放总薪资": daily_totals.values,
            }
        )

        output_filename = f"{os.path.basename(folder_path).replace('排班表', '')}薪资汇总.xlsx"
        output_path = os.path.join(folder_path, output_filename)
        print(f"  正在生成汇总表: {output_path}")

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

        print("处理完成。\n")


if __name__ == "__main__":
    generate_monthly_report()
