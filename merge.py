import os
import re
import sys
from datetime import datetime

import pandas as pd


def find_files_by_keyword(directory, keyword):
    """ 在指定目录下查找包含特定关键词且扩展名为 .xlsx 或 .xls 的文件。 返回匹配的文件列表。 """
    matched_files = []
    for file in os.listdir(directory):
        if keyword in file and (file.endswith('.xlsx') or file.endswith('.xls')):
            matched_files.append(file)
    return matched_files


def select_file_from_list(files, platform_name):
    """ 如果找到多个文件，让用户选择一个。 """
    if not files:
        return None
    if len(files) == 1:
        print(f"自动选择唯一的{platform_name}文件: {files[0]}")
        return files[0]
    print(f"\n找到多个{platform_name}相关文件:")
    for i, file in enumerate(files):
        print(f"{i + 1}. {file}")
    while True:
        try:
            choice = int(input(f"请选择要处理的{platform_name}文件序号: "))
            if 1 <= choice <= len(files):
                selected_file = files[choice - 1]
                print(f"您选择了: {selected_file}")
                return selected_file
            else:
                print("无效的序号，请重新输入。")
        except ValueError:
            print("请输入一个有效的数字序号。")


def extract_date_from_filename(filename):
    """从文件名中提取前8位数字作为日期"""
    match = re.search(r'(\d{8})', filename)
    if match:
        return match.group(1)
    else:
        # 如果没找到，默认返回今天日期
        print(f"警告：无法从文件名 '{filename}' 中提取日期，使用当前日期。")
        return datetime.now().strftime('%Y%m%d')


def parse_datetime_safe(value):
    """安全解析时间，失败返回 NaT。"""
    try:
        return pd.to_datetime(value) if pd.notna(value) else pd.NaT
    except Exception:
        return pd.NaT


def is_duty_period(order_time):
    """
    是否属于值班时段：
    1) 13:00 <= 下单时间 < 16:00
    2) 19:30 <= 下单时间 < 20:30
    """
    if pd.isna(order_time):
        return False
    total_minutes = order_time.hour * 60 + order_time.minute
    in_afternoon = 13 * 60 <= total_minutes < 16 * 60
    in_evening = 19 * 60 + 30 <= total_minutes < 20 * 60 + 30
    return in_afternoon or in_evening


def calculate_rider_punctuality():
    """ 计算骑手准时率和商圈准时率并输出CSV文件 """
    current_directory = os.getcwd()
    print(f"正在当前目录查找文件: {current_directory}")

    # --- 1. 查找并选择文件 ---
    ele_candidates = find_files_by_keyword(current_directory, "饿了么")
    meituan_candidates = find_files_by_keyword(current_directory, "美团")
    ele_merchants_candidates = find_files_by_keyword(current_directory, "饿商家分区")
    meituan_merchants_candidates = find_files_by_keyword(current_directory, "美商家分区")

    if not ele_candidates:
        print("错误：在当前目录下未找到包含 '饿了么' 关键词的 .xlsx/.xls 文件。")
        return False
    if not meituan_candidates:
        print("错误：在当前目录下未找到包含 '美团' 关键词的 .xlsx/.xls 文件。")
        return False
    if not ele_merchants_candidates:
        print("错误：在当前目录下未找到包含 '饿商家分区' 的 .xlsx/.xls 文件。")
        return False
    if not meituan_merchants_candidates:
        print("错误：在当前目录下未找到包含 '美商家分区' 的 .xlsx/.xls 文件。")
        return False

    selected_ele_file = select_file_from_list(ele_candidates, "饿了么")
    selected_meituan_file = select_file_from_list(meituan_candidates, "美团")
    selected_ele_merchants_file = select_file_from_list(ele_merchants_candidates, "饿商家分区")
    selected_meituan_merchants_file = select_file_from_list(meituan_merchants_candidates, "美商家分区")

    if not all(
            [selected_ele_file, selected_meituan_file, selected_ele_merchants_file, selected_meituan_merchants_file]):
        print("未成功选择所有文件，程序退出。")
        return False

    ele_file_path = os.path.join(current_directory, selected_ele_file)
    meituan_file_path = os.path.join(current_directory, selected_meituan_file)
    ele_merchants_file_path = os.path.join(current_directory, selected_ele_merchants_file)
    meituan_merchants_file_path = os.path.join(current_directory, selected_meituan_merchants_file)

    try:
        # --- 2. 处理饿了么商家分区数据 ---
        print("\n正在读取饿商家分区数据...")
        df_ele_merchants = pd.read_excel(ele_merchants_file_path)
        df_ele_merchants.columns = df_ele_merchants.columns.str.strip()
        required_merchant_cols = ['商家ID', '商圈']
        for col in required_merchant_cols:
            if col not in df_ele_merchants.columns:
                raise KeyError(f"饿商家分区文件缺少必要列: '{col}'")
        ele_merchant_to_district = dict(zip(df_ele_merchants['商家ID'], df_ele_merchants['商圈']))
        print(f"成功加载饿商家分区数据，共 {len(ele_merchant_to_district)} 个商家。")

        # --- 3. 处理美团商家分区数据 ---
        print("正在读取美商家分区数据...")
        df_meituan_merchants = pd.read_excel(meituan_merchants_file_path)
        df_meituan_merchants.columns = df_meituan_merchants.columns.str.strip()
        for col in required_merchant_cols:
            if col not in df_meituan_merchants.columns:
                raise KeyError(f"美商家分区文件缺少必要列: '{col}'")
        meituan_merchant_to_district = dict(zip(df_meituan_merchants['商家ID'], df_meituan_merchants['商圈']))
        print(f"成功加载美商家分区数据，共 {len(meituan_merchant_to_district)} 个商家。")

        # --- 4. 合并两个平台的商家到商圈映射 ---
        merchant_to_district_map = {}
        merchant_to_district_map.update(ele_merchant_to_district)
        merchant_to_district_map.update(meituan_merchant_to_district)
        print(f"已合并商家到商圈映射，总计 {len(merchant_to_district_map)} 个商家。")

        # --- 5. 处理饿了么订单数据 ---
        print("\n正在读取饿了么订单数据...")
        df_ele = pd.read_excel(ele_file_path)
        df_ele.columns = df_ele.columns.str.strip()

        ele_order_col = '订单号'
        ele_rider_col = '骑手名称'
        ele_time_status_col = '是否超平台期望时间'
        ele_merchant_id_col = '平台商家id'
        ele_merchant_name_col = '平台商家名称'

        ele_order_time_candidates = ['用户下单时间', '下单时间', '运单创建时间']
        ele_order_time_col = next((c for c in ele_order_time_candidates if c in df_ele.columns), None)
        if ele_order_time_col is None:
            raise KeyError(f"饿了么订单文件缺少下单时间列，候选列: {ele_order_time_candidates}")

        required_ele_cols = [ele_order_col, ele_rider_col, ele_time_status_col, ele_merchant_id_col,
                             ele_merchant_name_col, ele_order_time_col]
        missing_ele_cols = [col for col in required_ele_cols if col not in df_ele.columns]
        if missing_ele_cols:
            raise KeyError(f"饿了么订单文件缺少必要列: {missing_ele_cols}")

        df_ele_valid = df_ele[df_ele[ele_rider_col].notna() & (df_ele[ele_rider_col] != '')].copy()
        df_ele_valid['准时'] = df_ele_valid[ele_time_status_col].astype(str).str.strip().str.lower().isin(
            ['否', 'false'])
        df_ele_valid['下单时间'] = pd.to_datetime(df_ele_valid[ele_order_time_col], errors='coerce')
        df_ele_valid['值班时段'] = df_ele_valid['下单时间'].apply(is_duty_period)

        unknown_ele_merchant_ids = df_ele_valid[ele_merchant_id_col].map(lambda x: x not in ele_merchant_to_district)
        unknown_ele_merchants = df_ele_valid[unknown_ele_merchant_ids][
            [ele_merchant_id_col, ele_merchant_name_col]].drop_duplicates()
        unknown_ele_merchants['平台'] = '饿了么'
        unknown_ele_merchants.rename(columns={ele_merchant_id_col: '商家ID', ele_merchant_name_col: '商家名'},
                                     inplace=True)
        unknown_ele_merchants.reset_index(drop=True, inplace=True)

        df_ele_valid['商圈'] = df_ele_valid[ele_merchant_id_col].map(merchant_to_district_map)
        df_ele_valid['商圈'] = df_ele_valid['商圈'].fillna('未知商圈')
        print(f"饿了么有效订单数据: {len(df_ele_valid)} 条。")

        # --- 6. 处理美团订单数据 ---
        print("正在读取美团订单数据...")
        df_meituan = pd.read_excel(meituan_file_path)
        df_meituan.columns = df_meituan.columns.str.strip()

        mt_order_col = '订单号'
        mt_expected_time_col = '期望送达时间'
        mt_deliver_time_col = '送达时间'
        mt_order_time_col = '下单时间'
        mt_merchant_id_col = '商家ID'
        mt_merchant_name_col = '商家名'
        mt_riders_cols = ['经手骑手1', '经手骑手2', '经手骑手3', '经手骑手4', '经手骑手5']

        required_cols_mt = [mt_order_col, mt_expected_time_col, mt_deliver_time_col, mt_order_time_col, mt_merchant_id_col,
                            mt_merchant_name_col] + mt_riders_cols
        missing_cols_mt = [col for col in required_cols_mt if col not in df_meituan.columns]
        if missing_cols_mt:
            raise KeyError(f"美团订单文件缺少必要列: {missing_cols_mt}")

        expanded_data = []
        unknown_meituan_merchants_list = []

        for _, row in df_meituan.iterrows():
            order_no = row.get(mt_order_col, None)
            expected_time_str = row.get(mt_expected_time_col, None)
            deliver_time_str = row.get(mt_deliver_time_col, None)
            order_time_str = row.get(mt_order_time_col, None)
            merchant_id = row.get(mt_merchant_id_col, None)
            merchant_name = row.get(mt_merchant_name_col, None)

            expected_time = parse_datetime_safe(expected_time_str)
            deliver_time = parse_datetime_safe(deliver_time_str)
            order_time = parse_datetime_safe(order_time_str)

            is_on_time = pd.notna(deliver_time) and pd.notna(expected_time) and deliver_time <= expected_time
            duty_flag = is_duty_period(order_time)

            district = merchant_to_district_map.get(merchant_id, '未知商圈')

            if pd.notna(merchant_id) and merchant_id not in meituan_merchant_to_district:
                unknown_meituan_merchants_list.append({'商家ID': merchant_id, '商家名': merchant_name, '平台': '美团'})

            for rider_col in mt_riders_cols:
                rider_name = row.get(rider_col, None)
                if pd.notna(rider_name) and rider_name != '':
                    expanded_data.append({
                        '订单号': order_no,
                        '骑手名称': str(rider_name),
                        '准时': bool(is_on_time),
                        '商圈': district,
                        '下单时间': order_time,
                        '值班时段': duty_flag
                    })

        df_meituan_expanded = pd.DataFrame(expanded_data)
        if df_meituan_expanded.empty:
            df_meituan_expanded = pd.DataFrame(columns=['订单号', '骑手名称', '准时', '商圈', '下单时间', '值班时段'])
        print(f"美团展开后订单数据: {len(df_meituan_expanded)} 条。")

        unknown_meituan_merchants = pd.DataFrame(unknown_meituan_merchants_list)
        all_unknown_merchants = pd.concat([unknown_ele_merchants, unknown_meituan_merchants], ignore_index=True)
        all_unknown_merchants.drop_duplicates(inplace=True)

        if not all_unknown_merchants.empty:
            maintenance_folder = os.path.join(current_directory, "异常维护")
            os.makedirs(maintenance_folder, exist_ok=True)
            maintenance_filename = f"商家ID维护表.xlsx"
            maintenance_file_path = os.path.join(maintenance_folder, maintenance_filename)
            with pd.ExcelWriter(maintenance_file_path, engine='openpyxl') as writer:
                all_unknown_merchants.to_excel(writer, sheet_name='待维护商家', index=False)
            print(f"\n发现 {len(all_unknown_merchants)} 个未匹配的商家ID，已保存至: {maintenance_file_path}")
        else:
            print("\n未发现未匹配的商家ID。")

        # --- 7. 合并两个平台的订单数据 ---
        print("正在合并所有订单数据...")
        combined_df = pd.concat([df_ele_valid[['订单号', '骑手名称', '准时', '商圈', '下单时间', '值班时段']],
                                 df_meituan_expanded[['订单号', '骑手名称', '准时', '商圈', '下单时间', '值班时段']]],
                                ignore_index=True)

        if combined_df.empty:
            print("警告：合并后的数据为空，将生成空的输出文件。")
            result_df_rider = pd.DataFrame(columns=[
                '骑手姓名',
                '配送订单总数',
                '非值班订单总数',
                '非值班准时送达订单数量',
                '准时率',
                '值班订单总数',
                '值班准时送达订单数量',
                '值班准时率',
                '全天准时送达订单数量',
                '全天准时率'
            ])
            result_df_district = pd.DataFrame(
                columns=['商圈', '配送订单总数', '准时送达订单数量', '准时率', '今日订单总数'])
        else:
            # --- 8. 计算骑手准时率 ---
            print("正在计算骑手准时率...")
            all_day_stats = combined_df.groupby('骑手名称', dropna=False).agg(
                配送订单总数=('订单号', 'size'),
                全天准时送达订单数量=('准时', 'sum')
            ).reset_index()

            all_day_stats['全天准时送达订单数量'] = all_day_stats['全天准时送达订单数量'].astype(int)
            all_day_stats['全天准时率'] = all_day_stats.apply(
                lambda row: round(row['全天准时送达订单数量'] / row['配送订单总数'], 4) if row['配送订单总数'] > 0 else None,
                axis=1
            )

            non_duty_df = combined_df[~combined_df['值班时段']]
            non_duty_stats = non_duty_df.groupby('骑手名称', dropna=False).agg(
                非值班订单总数=('订单号', 'size'),
                非值班准时送达订单数量=('准时', 'sum')
            ).reset_index()
            if not non_duty_stats.empty:
                non_duty_stats['非值班准时送达订单数量'] = non_duty_stats['非值班准时送达订单数量'].astype(int)
            non_duty_stats['准时率'] = non_duty_stats.apply(
                lambda row: round(row['非值班准时送达订单数量'] / row['非值班订单总数'], 4) if row['非值班订单总数'] > 0 else None,
                axis=1
            )

            duty_df = combined_df[combined_df['值班时段']]
            duty_stats = duty_df.groupby('骑手名称', dropna=False).agg(
                值班订单总数=('订单号', 'size'),
                值班准时送达订单数量=('准时', 'sum')
            ).reset_index()
            if not duty_stats.empty:
                duty_stats['值班准时送达订单数量'] = duty_stats['值班准时送达订单数量'].astype(int)
            duty_stats['值班准时率'] = duty_stats.apply(
                lambda row: round(row['值班准时送达订单数量'] / row['值班订单总数'], 4) if row['值班订单总数'] > 0 else None,
                axis=1
            )

            rider_stats = all_day_stats.merge(non_duty_stats, on='骑手名称', how='left')
            rider_stats = rider_stats.merge(duty_stats, on='骑手名称', how='left')

            count_cols = ['非值班订单总数', '非值班准时送达订单数量', '值班订单总数', '值班准时送达订单数量']
            for col in count_cols:
                if col not in rider_stats.columns:
                    rider_stats[col] = 0
                rider_stats[col] = rider_stats[col].fillna(0).astype(int)

            rider_stats.rename(columns={'骑手名称': '骑手姓名'}, inplace=True)
            rider_cols = [
                '骑手姓名',
                '配送订单总数',
                '非值班订单总数',
                '非值班准时送达订单数量',
                '准时率',
                '值班订单总数',
                '值班准时送达订单数量',
                '值班准时率',
                '全天准时送达订单数量',
                '全天准时率'
            ]
            result_df_rider = rider_stats[rider_cols].sort_values(by='骑手姓名').reset_index(drop=True)

            # --- 9. 计算商圈准时率 ---
            print("正在计算商圈准时率...")
            punctuality_stats_district = combined_df.groupby('商圈', dropna=False).agg(
                配送订单总数=('订单号', 'size'),
                准时送达订单数量=('准时', 'sum')
            ).reset_index()

            # 【修改点】：新增“今日订单总数”列，逻辑上等于“配送订单总数”
            punctuality_stats_district['今日订单总数'] = punctuality_stats_district['配送订单总数']

            punctuality_stats_district['准时送达订单数量'] = punctuality_stats_district['准时送达订单数量'].astype(int)
            punctuality_stats_district['准时率'] = punctuality_stats_district.apply(
                lambda row: round(row['准时送达订单数量'] / row['配送订单总数'], 4) if row['配送订单总数'] > 0 else 0,
                axis=1
            )

            # 调整列顺序，把新增的列放进去
            cols = ['商圈', '今日订单总数', '配送订单总数', '准时送达订单数量', '准时率']
            result_df_district = punctuality_stats_district[cols].sort_values(by='商圈').reset_index(drop=True)

        # --- 10. 输出文件 ---
        output_date = extract_date_from_filename(selected_ele_file)
        rider_output_filename = f"{output_date}骑手准时率.csv"
        result_df_rider.to_csv(rider_output_filename, index=False, encoding='utf-8-sig')
        print(f"\n骑手准时率统计完成！结果已保存至: {rider_output_filename}")

        district_output_filename = f"{output_date}商圈准时率.xlsx"
        with pd.ExcelWriter(district_output_filename, engine='openpyxl') as writer:
            result_df_district.to_excel(writer, sheet_name='商圈准时率', index=False)
        print(f"商圈准时率统计完成！结果已保存至: {district_output_filename}")

        print("\n--- 骑手准时率 (前5条) ---")
        print(result_df_rider.head().to_string(index=False))
        print("\n--- 商圈准时率 ---")
        print(result_df_district.to_string(index=False))
        return True

    except FileNotFoundError as e:
        print(f"错误：找不到文件。请检查文件是否存在。详情: {e}")
        return False
    except KeyError as e:
        print(f"错误：文件列名不匹配。请确认文件格式是否与示例一致。详情: {e}")
        return False
    except Exception as e:
        print(f"发生未预期的错误: {e}")
        return False


if __name__ == "__main__":
    sys.exit(0 if calculate_rider_punctuality() else 1)
