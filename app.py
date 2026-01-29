import glob
import io
import os
import subprocess as sp
import tempfile
import time
import datetime
from openpyxl.comments import Comment
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo
from datetime import datetime
from bs4 import BeautifulSoup
import streamlit as st
import pandas as pd
import requests
import json
from urllib.parse import urlparse, parse_qs, urlencode
from components.newman_json_parser import extract_responses_from_newman_json
from components.self_heal import self_heal_testcases_from_newman
from components.utils import merge_schema_and_body, parse_curl_command, parse_headers, flatten_json, parse_body, resolve_ref, detect_swagger_for_endpoint, find_request_schema_for_endpoint, get_all_fields_from_schema, create_field_from_value
from components.generators import (
    fix_required_fields_in_testcases,
    generate_postman_collection,
    generate_pre_request_script,
    generate_postman_test,
    generate_advanced_testcases_with_ai,
    generate_postman_test_from_ai_case,
    generate_testcases_from_swagger,
    generate_simple_pre_request
)
from components.ui import render_dynamic_config, render_assertion_ui, render_header_config
import sys


# Hàm dự đoán số testcase cải tiến
def ensure_headers_in_testcases(testcases, base_headers):
    """Đảm bảo tất cả testcases đều có headers từ request gốc"""
    if not testcases or not base_headers:
        return testcases

    fixed_testcases = []
    for tc in testcases:
        # Tạo bản sao để không ảnh hưởng testcase gốc
        tc_copy = tc.copy()

        # Nếu không có modified_request, tạo mới
        if 'modified_request' not in tc_copy:
            tc_copy['modified_request'] = {}

        # Đảm bảo có headers trong modified_request
        if 'headers' not in tc_copy['modified_request']:
            tc_copy['modified_request']['headers'] = {}

        # Merge headers: ưu tiên headers đã có trong testcase, sau đó thêm từ base_headers
        current_headers = tc_copy['modified_request']['headers']

        # Nếu current_headers là list, convert sang dict
        if isinstance(current_headers, list):
            headers_dict = {}
            for h in current_headers:
                if isinstance(h, dict) and 'key' in h:
                    headers_dict[h['key']] = h.get('value', '')
            current_headers = headers_dict

        # Thêm headers từ base_headers nếu chưa có
        for key, value in base_headers.items():
            if key not in current_headers:
                current_headers[key] = value

        # Cập nhật lại headers trong testcase
        tc_copy['modified_request']['headers'] = current_headers

        fixed_testcases.append(tc_copy)

    return fixed_testcases


def predict_testcase_count(field_intelligence, request_info=None, response_info=None, has_swagger=False):
    """Dự đoán số testcase có thể sinh dựa trên nhiều yếu tố - ĐÃ TỐI ƯU"""

    base_testcases = 0
    detailed_breakdown = {}

    # 1. BASE TESTCASES (luôn có)
    base_testcases += 3  # Positive basic, 404, schema validation
    detailed_breakdown["Base Cases"] = 3

    # 2. FIELD INTELLIGENCE BASED
    field_based_cases = 0
    if field_intelligence:
        request_fields = {}
        for path, data in field_intelligence.items():
            if not any(prefix in path.lower() for prefix in ["response", "data.", "result.", "items.", "error"]):
                request_fields[path] = data

        if request_fields:
            field_details = {
                "required_fields": [],
                "enum_fields": [],
                "min_max_fields": [],
                "format_fields": [],
                "validation_fields": []
            }

            for path, data in request_fields.items():
                # Required fields
                if data.get('required', False):
                    field_details["required_fields"].append(path)
                    field_based_cases += 1  # Missing required

                # Enum fields
                if data.get('enum') and len(data['enum']) > 0:
                    field_details["enum_fields"].append(path)
                    field_based_cases += 2  # Invalid enum + Empty

                # Min/Max fields
                if data.get('min') is not None or data.get('max') is not None:
                    field_details["min_max_fields"].append(path)
                    field_based_cases += 2  # Below min + Above max

                # Format fields
                if data.get('format'):
                    field_details["format_fields"].append(path)
                    field_based_cases += 1  # Invalid format

                # AI Hint - chỉ thêm nếu có rule đặc biệt
                if data.get('ai_hint') and data['ai_hint'].strip():
                    if any(keyword in data['ai_hint'].lower() for keyword in
                           ['unique', 'duplicate', 'pattern', 'regex', 'must', 'required']):
                        field_details["validation_fields"].append(path)
                        field_based_cases += 1

            # Testcase tổng hợp chỉ khi có nhiều fields
            if len(request_fields) >= 3:
                field_based_cases += 1  # Multiple validation

            # Giới hạn: tối đa 3 testcases/field
            max_field_cases = len(request_fields) * 3
            field_based_cases = min(field_based_cases, max_field_cases)

            detailed_breakdown["Field Intelligence"] = field_based_cases
            detailed_breakdown["field_details"] = field_details

    base_testcases += field_based_cases

    # 3. HEADER BASED TESTCASES - CHỈ TẬP TRUNG VÀO AUTH HEADERS
    header_cases = 0
    header_details = []

    if request_info and 'headers' in request_info:
        headers = request_info['headers']

        if headers:
            # CHỈ QUAN TÂM ĐẾN AUTH/TOKEN HEADERS
            auth_header_patterns = {
                'authorization': ['Missing', 'Invalid format', 'Expired', 'Invalid token'],
                'authentication': ['Missing', 'Invalid format', 'Expired', 'Invalid hash', 'Invalid nonce'],
                'token': ['Missing', 'Invalid', 'Expired'],
                'api-key': ['Missing', 'Invalid'],
                'bearer': ['Missing', 'Invalid format', 'Expired']
            }

            # Tìm các auth headers trong request
            auth_headers_found = []
            for header_key in headers.keys():
                lower_key = header_key.lower()

                for pattern in auth_header_patterns.keys():
                    if pattern in lower_key:
                        auth_headers_found.append({
                            'header': header_key,
                            'pattern': pattern
                        })
                        break

            # CHỈ sinh testcases cho auth headers
            for auth_info in auth_headers_found[:2]:  # Tối đa 2 auth headers
                pattern = auth_info['pattern']
                header_key = auth_info['header']

                cases = auth_header_patterns.get(
                    pattern, ['Missing', 'Invalid'])
                header_cases += len(cases)

                header_details.append({
                    'header': header_key,
                    'type': 'Authentication',
                    'cases': cases,
                    'count': len(cases)
                })

            # Nếu không có auth headers, thêm 1 testcase chung cho headers
            if len(auth_headers_found) == 0 and len(headers) > 0:
                header_cases += 1  # Missing headers chung
                header_details.append({
                    'header': 'General Headers',
                    'type': 'General',
                    'cases': ['Missing all'],
                    'count': 1
                })

            # GIỚI HẠN: Tối đa 8 testcases cho headers
            header_cases = min(header_cases, 8)

    base_testcases += header_cases
    if header_cases > 0:
        detailed_breakdown["Header Cases"] = header_cases
        detailed_breakdown["header_details"] = header_details

    # 4. METHOD SPECIFIC CASES
    method_cases = 0
    if request_info and 'method' in request_info:
        method = request_info['method'].upper()
        method_specific = {
            'GET': ['Invalid query params', 'Pagination'],
            'POST': ['Duplicate creation', 'Large payload'],
            'PUT': ['Non-existent ID'],
            'PATCH': ['Invalid patch format'],
            'DELETE': ['Non-existent ID']
        }

        if method in method_specific:
            method_cases = len(method_specific[method])
            detailed_breakdown["Method Specific"] = {
                'method': method,
                'cases': method_specific[method],
                'count': method_cases
            }

    base_testcases += method_cases

    # 5. SECURITY CASES - CHỈ CẦN CƠ BẢN
    security_cases = 3  # SQLi, XSS, Rate limit
    detailed_breakdown["Security Cases"] = security_cases
    base_testcases += security_cases

    # 6. BUSINESS LOGIC CASES
    business_cases = 0
    if field_intelligence:
        # Chỉ thêm nếu có business rule rõ ràng
        has_business_rule = False

        for data in field_intelligence.values():
            desc = data.get('description', '').lower()
            ai_hint = data.get('ai_hint', '').lower()

            # Kiểm tra business rule trong description hoặc ai_hint
            business_keywords = ['unique', 'duplicate', 'trùng lặp', 'không được trùng', 'không trùng', 'duy nhất',
                                 'hạn mức', 'giới hạn', 'maximum', 'minimum',
                                 'định dạng', 'pattern', 'regex', 'format',
                                 'bắt buộc', 'required', 'phải có']

            if any(keyword in desc for keyword in business_keywords) or \
               any(keyword in ai_hint for keyword in business_keywords):
                has_business_rule = True
                break

        if has_business_rule:
            business_cases = 2  # 2 testcases cho business rule
            detailed_breakdown["Business Logic"] = business_cases

    base_testcases += business_cases

    # 7. SWAGGER BASED (nếu có)
    if has_swagger:
        swagger_cases = 2  # Schema validation, parameter types
        detailed_breakdown["Swagger Based"] = swagger_cases
        base_testcases += swagger_cases

    # 8. RESPONSE BASED
    response_cases = 0
    if response_info and 'response_json' in response_info:
        response = response_info['response_json']
        if isinstance(response, dict):
            response_cases = 2  # Error response, schema validation

            # Thêm pagination test nếu có
            if any(key in str(response).lower() for key in ['page', 'pagination', 'limit', 'offset']):
                response_cases += 1

            detailed_breakdown["Response Based"] = response_cases

    base_testcases += response_cases

    # 9. EDGE CASES - CHỈ CẦN CƠ BẢN
    edge_cases = 2  # Unicode, large data
    detailed_breakdown["Edge Cases"] = edge_cases
    base_testcases += edge_cases

    # TÍNH TOÁN TỔNG VÀ ĐIỀU CHỈNH
    # Dựa trên số lượng fields để điều chỉnh hợp lý
    if field_intelligence:
        request_field_count = sum(1 for path in field_intelligence.keys()
                                  if not any(prefix in path.lower() for prefix
                                             in ["response", "data.", "result.", "items.", "error"]))

        # Công thức điều chỉnh dựa trên số fields
        if request_field_count <= 5:
            # Ít fields: giữ nguyên
            total = base_testcases
        elif request_field_count <= 10:
            # Trung bình: giảm 20%
            total = int(base_testcases * 0.8)
        else:
            # Nhiều fields: giảm 40%
            total = int(base_testcases * 0.6)
    else:
        total = base_testcases

    # Giới hạn cuối cùng: không còn kẹp cứng 10-40, chỉ đảm bảo >=1
    total = max(1, total)

    return int(total), detailed_breakdown


def normalize_headers(headers):
    """
    Chuẩn hóa headers nhưng GIỮ NGUYÊN TẤT CẢ
    """
    if not headers:
        return []

    normalized = []

    for h in headers:
        if isinstance(h, dict):
            # Tạo bản sao của header
            header_copy = h.copy()

            # Đảm bảo có đủ các trường cần thiết cho Postman
            # NHƯNG KHÔNG XÓA BẤT KỲ TRƯỜNG NÀO

            # Nếu có 'name' nhưng không có 'key', thêm 'key' từ 'name'
            if "name" in header_copy and "key" not in header_copy:
                header_copy["key"] = header_copy["name"]

            # Đảm bảo có 'type' mặc định
            if "type" not in header_copy:
                header_copy["type"] = "text"

            # THÊM TẤT CẢ headers, không kiểm tra key có rỗng hay không
            # Vì AI collection có thể có headers đặc biệt
            normalized.append(header_copy)

    print(f"Debug: Sau khi normalize - Số headers: {len(normalized)}")
    return normalized


def decode_newman_response(response_info):
    """
    Decode Newman response từ nhiều định dạng khác nhau
    """
    if not response_info:
        return {}

    # Thử tất cả các field có thể chứa response
    fields_to_try = ['stream', 'body', 'text', 'response']

    for field in fields_to_try:
        if field in response_info:
            data = response_info[field]

            # Case 1: String JSON
            if isinstance(data, str) and data.strip():
                # Clean string
                clean_data = data.strip()
                if clean_data and clean_data not in ['{}', '[]', '']:
                    try:
                        return json.loads(clean_data)
                    except:
                        continue

            # Case 2: Dict (đã là JSON)
            elif isinstance(data, dict):
                return data

            # Case 3: List of ints (bytes array)
            elif isinstance(data, list) and data:
                # Check if it's bytes array [123, 34, ...]
                if all(isinstance(x, int) for x in data[:10]):
                    try:
                        # Convert to string
                        json_str = ''.join(chr(x) for x in data)
                        if json_str.strip().startswith('{'):
                            return json.loads(json_str)
                    except:
                        continue

    # Fallback: tìm trong tất cả values
    def find_json_in_dict(d, depth=0):
        if depth > 3:  # Giới hạn depth
            return None

        if isinstance(d, str) and d.strip():
            clean = d.strip()
            if clean.startswith('{') and clean.endswith('}'):
                try:
                    return json.loads(clean)
                except:
                    pass

        elif isinstance(d, dict):
            for k, v in d.items():
                result = find_json_in_dict(v, depth + 1)
                if result:
                    return result

        elif isinstance(d, list):
            for item in d[:5]:  # Check first 5 items
                result = find_json_in_dict(item, depth + 1)
                if result:
                    return result

        return None

    json_data = find_json_in_dict(response_info)
    if json_data:
        return json_data

    return {"error": "Cannot decode response", "available_keys": list(response_info.keys())}

# Sử dụng trong phần extract:
# response_body = decode_newman_response(response_info)


def build_actual_map_from_html(html_content):
    soup = BeautifulSoup(html_content, 'html.parser')
    actual_map = {}       # tc_index (0-based) → actual info
    actual_items = []
    request_index = -1    # tăng khi gặp request name (card-title)

    for card in soup.find_all('div', class_='card'):
        title_tag = card.find('h5', class_='card-title')
        if not title_tag:
            continue
        req_name = title_tag.get_text(strip=True)
        request_index += 1

        # Lấy status từ badge
        badge = card.find('span', class_='badge')
        status = 200
        if badge:
            try:
                status = int(badge.get_text(strip=True).strip())
            except:
                pass

        # Lấy response body (chỉ lấy code cuối cùng trong card, thường là response)
        code_tags = card.find_all('code', class_='prettyPrint')
        response_body = None
        for code in code_tags[::-1]:  # lấy từ dưới lên để ưu tiên response
            text = code.get_text(strip=False).strip()
            if not text:
                continue
            try:
                body = json.loads(text)
                if isinstance(body, dict) and ("message" in body or "data" in body or "status" in body):
                    response_body = body
                    break
            except:
                continue

        if response_body is not None:
            actual_map[request_index] = {
                "status": status,
                "body": json.dumps(response_body, ensure_ascii=False, indent=2),
                "request_name": req_name
            }
            actual_items.append({
                "index": request_index,
                "request_name": req_name,
                "status": status,
                "response_body": response_body
            })

    print(
        f"Debug: Mapped {len(actual_map)} responses for {request_index + 1} requests")
    return actual_map, actual_items, {}  # bỏ actual_by_name vì quay về index


REPORT_DIR = os.path.join(tempfile.gettempdir(), "streamlit_newman_reports")
os.makedirs(REPORT_DIR, exist_ok=True)

# ====================== KHỞI TẠO SESSION STATE AN TOÀN ======================
defaults = {
    "response_json_excel": None,
    "response_status_code": None,
    "current_tc": None,
    "dynamic_configs": {},
    "header_configs": {},
    "save_to_collection": False,
    "collection_var_name": None,
    "editor_version": 0,
    "editor": {
        "method": "GET",
        "url": "",
        "query_params": {},
        "headers": {},
        "body_type": "none",
        "body_formdata": {},
        "body_urlencoded": {},
        "body_raw": ""
    },
    "curl_response_json": None,
    "curl_response": None,
    "is_json_response": False,
    "swagger_data": None,
    "swagger_file": None,
    "generated_testcases": None,
    "assertions_excel": {},
    "selected_status_excel": 200,
    "assertions_curl": {},
    "selected_status_curl": 200,
    "last_collection_json": None,
    "last_fixed_collection_json": None,
    "newman_report": None,
    "html_report_content": None,
    "actual_responses_temp_path": None,  # Mới: lưu đường dẫn file actual tạm
    "show_field_intelligence": False,  # Toggle hiển thị phần Field Intelligence
    "field_intelligence": {},
    "swagger_files": {},  # Thêm dòng này để lưu Swagger files
    "detect_swagger_for_endpoint": None,  # Thêm dòng này
    "ai_help_enabled": True,
    "field_intelligence_edited": {}
}

for key, value in defaults.items():
    if key not in st.session_state:
        if isinstance(value, dict):
            st.session_state[key] = value.copy()
        else:
            st.session_state[key] = value

# ====================== LOAD SWAGGER FILES ======================
# Thêm đoạn này sau khi khởi tạo session state


def load_swagger_files():
    """Load tất cả Swagger files từ thư mục"""
    swagger_dir = "swagger_files"
    swagger_files = {}

    if os.path.exists(swagger_dir):
        for file_path in glob.glob(os.path.join(swagger_dir, "*.json")):
            try:
                with open(file_path, 'r', encoding='utf-8') as f:
                    swagger_data = json.load(f)
                    file_name = os.path.basename(file_path)
                    swagger_files[file_name] = swagger_data

                    # Debug structure
                    print(f"✅ Đã load Swagger file: {file_name}")
                    if 'paths' in swagger_data:
                        print(f"  - Có {len(swagger_data['paths'])} paths")
                        # In ra 5 paths đầu tiên
                        for i, path in enumerate(list(swagger_data['paths'].keys())[:5]):
                            print(f"  - Path {i+1}: {path}")
                    else:
                        print(f"  - KHÔNG có paths!")

            except Exception as e:
                print(f"❌ Lỗi khi load {file_path}: {e}")

    return swagger_files


# Load Swagger files nếu chưa có
if not st.session_state.swagger_files:
    st.session_state.swagger_files = load_swagger_files()
    print(f"Loaded {len(st.session_state.swagger_files)} Swagger files")
for file, data in st.session_state.swagger_files.items():
    print(f"- {file}: {len(data.get('paths', {}))} paths")
# Import hàm detect từ utils

# Lưu hàm vào session state (dưới dạng lambda để truyền swagger_files)
st.session_state.detect_swagger_for_endpoint = lambda url, method: detect_swagger_for_endpoint(
    url, method, st.session_state.swagger_files
)
# ====================== KHỞI TẠO SESSION STATE AN TOÀN ======================
st.set_page_config(
    page_title="API Testcase → Postman Script Generator",
    layout="wide",
    initial_sidebar_state="expanded"
)
# ====================== SIDEBAR: ĐIỀU HƯỚNG & CẤU HÌNH CHUNG ======================
with st.sidebar:
    st.markdown("## Auto generate Postman Test Scripts")
    st.markdown("---")

    # Chọn tab chính
    st.markdown("### Chức năng chính")
    selected_tab = st.radio(
        "Chọn module:",
        ["📁 Từ Excel", "🔗 Paste cURL & AI", "🔄 Run & Heal Collection"],
        index=1
    )

    st.markdown("---")

    # Cấu hình AI model
    st.markdown("### Cấu hình AI")
    ai_model = st.selectbox(
        "Chọn AI model",
        ["Gemini 2.5 Pro (Ổn định)", "Grok (xAI)", "Gemini 3 Pro Preview (Thinking)",
         "Gemini 3 Flash Preview (Nhanh nhất)", "Deep Research Pro Preview (Nghiên cứu sâu)", "GPT-4o (OpenAI)"],
        index=0
    )
    st.session_state.ai_model_select = ai_model

    st.markdown("---")

    # Thông tin hệ thống
    st.markdown("### ℹ️ Thông tin hệ thống")
    st.caption(f"Python: {sys.version.split()[0]}")
    st.caption(f"Streamlit: {st.__version__}")

    if "all_swagger_files" in st.session_state:
        st.caption(f"Swagger files: {len(st.session_state.all_swagger_files)}")

    st.markdown("---")

    # Reset button trong sidebar
    if st.button("🔄 Reset tất cả dữ liệu", type="secondary", use_container_width=True):
        for key in list(st.session_state.keys()):
            if key in defaults:
                if isinstance(defaults[key], dict):
                    st.session_state[key] = defaults[key].copy()
                else:
                    st.session_state[key] = defaults[key]
        st.rerun()


# ====================== CONTAINER CHÍNH ======================
main_container = st.container()
with main_container:
    # Map selected tab từ sidebar
    if "📁 Từ Excel" in selected_tab:
        tab_to_show = "excel"
    elif "🔗 Paste cURL & AI" in selected_tab:
        tab_to_show = "curl"
    else:
        tab_to_show = "heal"

    # ==================== TAB 1: TỪ EXCEL ====================
    if tab_to_show == "excel":
        st.header("📁 Import từ Excel Testcases")

        with st.container():
            st.markdown("### 1️⃣ Upload File Excel")
            uploaded_file = st.file_uploader(
                "Kéo thả hoặc chọn file Excel testcase",
                type=["xlsx"],
                help="File Excel cần có các cột: Mã trường hợp kiểm thử, Mục đích kiểm thử, Method, Endpoint, Headers, Body Type, Body, Code trả về mong muốn"
            )

        if uploaded_file:
            with st.container():
                col1, col2 = st.columns([3, 1])
                with col1:
                    st.success(f"✅ Đã upload: **{uploaded_file.name}**")
                with col2:
                    if st.button("📊 Xem Preview", use_container_width=True):
                        st.session_state.show_excel_preview = True

            if st.session_state.get("show_excel_preview", False):
                with st.expander("📋 Preview Data Excel", expanded=True):
                    df = pd.read_excel(uploaded_file)
                    df.columns = df.columns.str.strip()
                    COLUMN_MAP = {
                        "Mã trường hợp kiểm thử": "tc_id",
                        "Mục đích kiểm thử": "description",
                        "Method": "method",
                        "Endpoint": "endpoint",
                        "Headers": "headers",
                        "Body Type": "body_type",
                        "Body": "body",
                        "Code trả về mong muốn": "expected_status",
                    }
                    df = df.rename(columns=COLUMN_MAP)
                    df["expected_status"] = pd.to_numeric(
                        df["expected_status"], errors="coerce").fillna(200).astype(int)
                    st.dataframe(df, use_container_width=True)

            with st.container():
                st.markdown("### 2️⃣ Chọn Testcase để Thực thi")

                if "df" not in locals():
                    df = pd.read_excel(uploaded_file)
                    df.columns = df.columns.str.strip()
                    df = df.rename(columns=COLUMN_MAP)

                col1, col2 = st.columns([2, 1])
                with col1:
                    selected_tc = st.selectbox(
                        "Chọn testcase theo ID",
                        df["tc_id"].tolist(),
                        index=0 if "current_tc" not in st.session_state else df["tc_id"].tolist().index(
                            st.session_state.current_tc) if st.session_state.current_tc in df["tc_id"].tolist() else 0
                    )

                with col2:
                    st.metric("Tổng testcases", len(df))

                if st.session_state.current_tc != selected_tc:
                    st.session_state.current_tc = selected_tc
                    st.session_state.response_json_excel = None
                    st.session_state.response_status_code = None
                    st.session_state.dynamic_configs = {}
                    st.session_state.header_configs = {}

                row = df[df["tc_id"] == selected_tc].iloc[0]

                # Hiển thị thông tin testcase
                with st.container():
                    st.markdown("#### 📝 Thông tin Testcase")
                    info_cols = st.columns(4)
                    with info_cols[0]:
                        st.metric("Method", row["method"])
                    with info_cols[1]:
                        st.metric("Expected Status", row["expected_status"])
                    with info_cols[2]:
                        st.metric("Body Type", row.get("body_type", "none"))
                    with info_cols[3]:
                        st.metric("Endpoint", row["endpoint"][:30] + "..." if len(
                            row["endpoint"]) > 30 else row["endpoint"])

                # Thực thi API
                with st.container():
                    st.markdown("### 3️⃣ Thực thi API")
                    col1, col2, col3 = st.columns([1, 1, 2])

                    with col1:
                        if st.button("▶️ Chạy API", type="primary", use_container_width=True, key="run_excel"):
                            try:
                                headers = parse_headers(
                                    row.get("headers"), row.get("body_type"))
                                mode, body = parse_body(
                                    row.get("body_type"), row.get("body"))
                                kwargs = {"method": row["method"], "url": row["endpoint"],
                                          "headers": headers, "timeout": 15}
                                if mode == "json":
                                    kwargs["json"] = body
                                elif mode == "data":
                                    kwargs["data"] = body
                                response = requests.request(**kwargs)
                                st.session_state.response_status_code = response.status_code
                                try:
                                    resp_json = response.json()
                                    st.session_state.response_json_excel = resp_json
                                except:
                                    st.session_state.response_json_excel = {
                                        "error": response.text}
                                if response.status_code != row["expected_status"]:
                                    st.warning(
                                        f"⚠️ Mã trạng thái không khớp: nhận {response.status_code}, mong đợi {row['expected_status']}")
                            except Exception as e:
                                st.error(str(e))

                    with col2:
                        if st.button("🔄 Reset kết quả", type="secondary", use_container_width=True):
                            st.session_state.response_json_excel = None
                            st.session_state.response_status_code = None

                    if st.session_state.response_status_code:
                        with col3:
                            status_color = "green" if st.session_state.response_status_code == row[
                                "expected_status"] else "red"
                            st.markdown(f"""
                            <div style="background-color: {status_color}20; padding: 10px; border-radius: 5px; border-left: 5px solid {status_color};">
                                <strong>Status:</strong> <span style="color: {status_color}; font-weight: bold;">{st.session_state.response_status_code}</span> |
                                <strong>Expected:</strong> {row["expected_status"]} |
                                <strong>Match:</strong> {"✅" if st.session_state.response_status_code == row["expected_status"] else "❌"}
                            </div>
                            """, unsafe_allow_html=True)

                # Hiển thị kết quả
                if st.session_state.response_json_excel is not None:
                    with st.container():
                        st.markdown("#### 📥 Response từ API")
                        tab1, tab2 = st.tabs(
                            ["📊 JSON Response", "📋 Raw Response"])

                        with tab1:
                            st.json(
                                st.session_state.response_json_excel, expanded=False)

                        with tab2:
                            st.code(json.dumps(
                                st.session_state.response_json_excel, indent=2), language="json")

                    # Dynamic config và Header config
                    with st.container():
                        st.markdown("### 4️⃣ Cấu hình động & Headers")
                        config_tabs = st.tabs(
                            ["⚙️ Dynamic Config", "📋 Header Config"])

                        with config_tabs[0]:
                            render_dynamic_config(row, row.get(
                                "body"), row.get("body_type"), selected_tc, df)

                        with config_tabs[1]:
                            render_header_config(row.get("headers"), row.get(
                                "body_type"), selected_tc, df)

                    # Assertions
                    with st.container():
                        st.markdown("### 5️⃣ Assertions & Scripts")
                        render_assertion_ui(row, st.session_state.response_json_excel,
                                            row["expected_status"], prefix="excel")

                        assertions_current = st.session_state.get(
                            "assertions_excel", {})
                        if assertions_current:
                            script_tabs = st.tabs(
                                ["📜 Pre-request Script", "🧪 Test Script"])

                            with script_tabs[0]:
                                pre_script = generate_pre_request_script(row, st.session_state.dynamic_configs, st.session_state.header_configs,
                                                                         save_to_collection=st.session_state.save_to_collection,
                                                                         collection_var_name=st.session_state.collection_var_name)
                                st.code(pre_script, language="javascript")
                                st.download_button("⬇️ Tải Pre-request Script", pre_script,
                                                   file_name=f"pre_request_{selected_tc}.js",
                                                   mime="text/javascript")

                            with script_tabs[1]:
                                test_script = generate_postman_test(
                                    assertions_current, st.session_state.get("selected_status_excel", 200))
                                st.code(test_script, language="javascript")
                                st.download_button("⬇️ Tải Test Script", test_script,
                                                   file_name=f"test_{selected_tc}.js",
                                                   mime="text/javascript")
                        else:
                            st.info(
                                "ℹ️ Chưa có assertions nào được cấu hình. Hãy thêm assertions ở trên.")

        else:
            with st.container():
                st.info("""
                ### 📋 Hướng dẫn sử dụng
                1. **Upload file Excel** chứa testcases
                2. **Chọn testcase** từ danh sách
                3. **Chạy API** để lấy response thực tế
                4. **Cấu hình dynamic values và headers**
                5. **Thêm assertions** và generate Postman scripts
                6. **Tải về scripts** để sử dụng trong Postman
                """)

    # ==================== TAB 2: PASTE cURL + AI ====================
    elif tab_to_show == "curl":
        st.header("cURL to AI Testcases Generator")

        # Container 1: Nhập cURL
        with st.container():
            st.markdown("### 1️⃣ Nhập cURL Command")
            col1, col2 = st.columns([3, 1])
            st.markdown('<div style="padding-top: 40px;"></div>',
                        unsafe_allow_html=True)
            with col1:

                curl_input = st.text_area(
                    "Paste cURL command vào đây",
                    height=200,
                    placeholder="curl -X POST https://api.example.com/users \\\n -H 'Content-Type: application/json' \\\n -d '{\"name\": \"John\", \"email\": \"john@example.com\"}'",
                    key="curl_input_area"
                )

            with col2:
                st.markdown("###")

                if st.button("🔍 Parse cURL", type="primary", use_container_width=True, disabled=not curl_input.strip()):
                    if curl_input.strip():
                        try:
                            parsed = parse_curl_command(curl_input)
                            base_url = parsed["url"]
                            query_params = {}
                            if "?" in parsed["url"]:
                                base_url, query_str = parsed["url"].split(
                                    "?", 1)
                                parsed_qs = parse_qs(query_str)
                                query_params = {k: v[0] if len(
                                    v) == 1 else v for k, v in parsed_qs.items()}
                            st.session_state.editor = {
                                "method": parsed["method"], "url": base_url, "query_params": query_params,
                                "headers": parsed["headers"].copy(), "body_type": parsed.get("body_type", "none")
                            }
                            if parsed.get("formdata"):
                                st.session_state.editor["body_formdata"] = parsed["formdata"]
                                st.session_state.editor["body_type"] = "form-data"
                            elif parsed.get("urlencoded"):
                                st.session_state.editor["body_urlencoded"] = parsed["urlencoded"]
                                st.session_state.editor["body_type"] = "urlencoded"
                            elif parsed.get("json") is not None:
                                st.session_state.editor["body_raw"] = json.dumps(
                                    parsed["json"], ensure_ascii=False, indent=2)
                                st.session_state.editor["body_type"] = "raw"
                            elif parsed.get("data"):
                                st.session_state.editor["body_raw"] = parsed["data"]
                                st.session_state.editor["body_type"] = "raw"
                            # Detect Swagger ngay sau khi parse cURL
                            try:
                                url_for_detect = st.session_state.editor.get(
                                    "url", "")
                                method_for_detect = st.session_state.editor.get(
                                    "method", "GET")
                                if url_for_detect and st.session_state.get("detect_swagger_for_endpoint"):
                                    swagger_data, swagger_file = st.session_state.detect_swagger_for_endpoint(
                                        url_for_detect, method_for_detect
                                    )
                                    if swagger_data:
                                        st.session_state.swagger_data = swagger_data
                                        st.session_state.swagger_file = swagger_file
                                    else:
                                        st.session_state.swagger_data = None
                                        st.session_state.swagger_file = None
                            except Exception:
                                pass

                            # Reset field intelligence để reload theo nguồn mới
                            for key in ["field_intelligence", "field_intelligence_edited", "last_field_intelligence_prompt"]:
                                if key in st.session_state:
                                    del st.session_state[key]
                            st.session_state.editor_version += 1
                            st.success(
                                "Parse cURL thành công! Dữ liệu đã được điền vào các tab bên dưới 🟢")
                            st.rerun()
                        except Exception as e:
                            st.error(f"Lỗi khi parse cURL: {e}")
                    else:
                        st.warning("Vui lòng paste một lệnh cURL hợp lệ")

                if st.button("🗑️ Clear Editor", type="secondary", use_container_width=True):
                    st.session_state.editor = {
                        "method": "GET", "url": "", "query_params": {}, "headers": {}, "body_type": "none",
                        "body_formdata": {}, "body_urlencoded": {}, "body_raw": ""
                    }
                    keys_to_reset = [
                        "assertions_curl", "selected_status_curl", "curl_response",
                        "curl_response_json", "response_status_code", "generated_testcases",
                        "last_collection_json", "show_field_intelligence", "ai_help_enabled",  # <-- THÊM 2 KEY NÀY
                        "field_intelligence", "field_intelligence_edited"  # <-- VÀ 2 KEY NÀY
                    ]
                    for key in keys_to_reset:
                        if key in st.session_state:
                            del st.session_state[key]
                    st.session_state.editor_version += 1
                    st.session_state.swagger_data = None
                    st.session_state.swagger_file = None
                    st.success("Đã xóa sạch editor và dữ liệu liên quan!")
                    st.rerun()
        st.markdown("---")
        # Container 2: Request Editor
        if st.session_state.get("editor", {}).get("url"):
            with st.container():
                st.subheader("2. Request Editor")

                # Dùng 3 cột: Method | URL (rộng) | Send (nút)
                col_method, col_url, col_send = st.columns(
                    [1, 5, 1.2])  # Tỷ lệ: nhỏ - lớn - vừa

                with col_method:
                    st.session_state.editor["method"] = st.selectbox(
                        "Method",
                        ["GET", "POST", "PUT", "PATCH",
                            "DELETE", "HEAD", "OPTIONS"],
                        index=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"].index(
                            st.session_state.editor["method"]
                        ),
                        key="method_select",
                        label_visibility="visible"  # giữ label để rõ ràng
                    )

                with col_url:
                    st.session_state.editor["url"] = st.text_input(
                        "URL",
                        value=st.session_state.editor["url"],
                        placeholder="https://api.example.com/endpoint",
                        key="url_input",
                        label_visibility="visible"
                    )

                with col_send:
                    # Dùng container để nút nằm dưới cùng hàng, căn chỉnh đẹp
                    # khoảng cách nhỏ để nút thẳng hàng
                    st.markdown("<div style='height: 28px;'></div>",
                                unsafe_allow_html=True)
                    if st.button("Send Request", type="primary", use_container_width=True, key="send_request"):
                        try:
                            url_input = st.session_state.editor["url"].strip()
                            if not url_input:
                                st.error(
                                    "Vui lòng nhập URL trước khi gửi request! (Ví dụ: https://api.example.com/users)")
                                st.stop()

                            # Tự động thêm https:// nếu thiếu scheme
                            if not url_input.lower().startswith(('http://', 'https://')):
                                url_input = 'https://' + url_input.lstrip('/')
                                st.info(
                                    f"Đã tự động thêm https:// → URL cuối: **{url_input}**")

                            full_url = url_input

                            # Thêm query params nếu có
                            if st.session_state.editor.get("query_params"):
                                full_url += ("?" if "?" not in full_url else "&") + \
                                    urlencode(
                                        st.session_state.editor["query_params"], doseq=True)

                            # Hiển thị URL cuối (có thể bỏ nếu không cần)
                            # st.info(f"Đang gửi request tới: **{full_url}**")

                            headers = st.session_state.editor["headers"].copy()
                            body_type = st.session_state.editor["body_type"]
                            kwargs = {
                                "method": st.session_state.editor["method"].upper(),
                                "url": full_url,
                                "headers": headers,
                                "timeout": 60
                            }

                            has_file = False

                            if body_type == "none":
                                pass

                            elif body_type == "form-data":
                                form_data_dict = st.session_state.editor["body_formdata"].copy(
                                )
                                files = {}
                                data = {}
                                for key, item in form_data_dict.items():
                                    field_type = item.get("type", "Text")
                                    if field_type == "File":
                                        uploaded_file = item.get(
                                            "uploaded_file")
                                        if uploaded_file is not None:
                                            files[key] = (uploaded_file.name, uploaded_file.getvalue(),
                                                          uploaded_file.type or 'application/octet-stream')
                                            has_file = True
                                        else:
                                            files[key] = (
                                                '', '', 'application/octet-stream')
                                    else:
                                        data[key] = item.get("value", "")
                                if files:
                                    kwargs["files"] = files
                                if data:
                                    kwargs["data"] = data
                                headers.pop("Content-Type", None)

                            elif body_type == "x-www-form-urlencoded":
                                kwargs["data"] = urlencode(
                                    st.session_state.editor["body_urlencoded"])

                            elif body_type == "raw":
                                raw_body = st.session_state.editor["body_raw"].strip(
                                )
                                if raw_body:
                                    content_type = headers.get(
                                        "Content-Type", "").lower()
                                    if "application/json" in content_type or raw_body.startswith(("{", "[")):
                                        try:
                                            kwargs["json"] = json.loads(
                                                raw_body)
                                        except json.JSONDecodeError as e:
                                            st.error(
                                                f"JSON body không hợp lệ: {e}")
                                            st.stop()
                                    else:
                                        kwargs["data"] = raw_body

                            # Gửi request
                            response = requests.request(**kwargs)
                            st.session_state.curl_response = response
                            st.session_state.response_status_code = response.status_code

                            content_type_resp = response.headers.get(
                                'content-type', '')
                            if 'application/json' in content_type_resp:
                                try:
                                    st.session_state.curl_response_json = response.json()
                                    st.session_state.is_json_response = True
                                except:
                                    st.session_state.curl_response_json = response.text
                                    st.session_state.is_json_response = False
                            else:
                                st.session_state.curl_response_json = response.text
                                st.session_state.is_json_response = False

                            st.success(
                                f"Thành công! Status code: **{response.status_code}**")
                            if has_file:
                                st.info(
                                    "File đã được gửi dưới dạng multipart/form-data (có binary)")
                            # Merge Field Intelligence khi có body JSON từ request đã gửi
                            if st.session_state.get("is_json_response", False) and isinstance(st.session_state.curl_response_json, dict):
                                # Lấy body_example từ request (body mà user đã nhập)
                                body_example = st.session_state.editor.get(
                                    "body_parsed", {})
                                current_body_type = st.session_state.editor.get(
                                    "body_type", "none")

                                if current_body_type == "form-data":
                                    formdata = st.session_state.editor.get(
                                        "body_formdata", {}) or {}
                                    body_example = {}
                                    for k, item in formdata.items():
                                        if not isinstance(item, dict):
                                            body_example[k] = item
                                            continue
                                        field_type = item.get("type", "Text")
                                        if field_type == "File":
                                            body_example[k] = item.get(
                                                "value") or item.get("filename") or "<file>"
                                        else:
                                            body_example[k] = item.get(
                                                "value", "")

                                elif current_body_type == "x-www-form-urlencoded":
                                    body_example = st.session_state.editor.get(
                                        "body_urlencoded", {}) or {}

                                elif not body_example and st.session_state.editor.get("body_raw"):
                                    try:
                                        body_example = json.loads(
                                            st.session_state.editor["body_raw"])
                                    except:
                                        pass

                                merged_fields = merge_schema_and_body(  # hàm bạn đã thêm vào utils.py
                                    st.session_state.get("swagger_data"),
                                    st.session_state.editor["method"].lower(),
                                    st.session_state.editor["url"],
                                    body_example
                                )

                                # Giữ lại mô tả cũ của user nếu có (description & ai_hint)
                                old_fields = st.session_state.get(
                                    "field_intelligence", {})
                                for path, data in merged_fields.items():
                                    if path in old_fields:
                                        data["description"] = old_fields[path].get(
                                            "description", "")
                                        data["ai_hint"] = old_fields[path].get(
                                            "ai_hint", "")

                                st.session_state.field_intelligence = merged_fields
                            #     st.success(
                            #         "Đã parse và merge fields từ body/schema (bạn có thể chỉnh mô tả ở phần 3.5 nếu bật toggle)")
                            # # Detect Swagger (giữ nguyên logic)
                            url_for_detect = st.session_state.editor["url"]
                            method_for_detect = st.session_state.editor["method"].upper(
                            )
                            # Trong phần send request, kiểm tra Swagger detection
                            if url_for_detect and url_for_detect.strip():
                                # Debug: hiển thị thông tin endpoint
                                parsed_url = urlparse(url_for_detect)
                                endpoint_path = parsed_url.path
                                # st.info(
                                #     f"Debug - Đang tìm Swagger cho: {endpoint_path} ({method_for_detect})")

                                # In ra tất cả paths từ Swagger files để debug
                                # with st.expander("🔍 Debug Swagger Paths", expanded=False):
                                #     st.write(
                                #         "### Các paths có trong Swagger files:")
                                #     for swagger_file, swagger_data in st.session_state.swagger_files.items():
                                #         if 'paths' in swagger_data:
                                #             st.write(
                                #                 f"**File: {swagger_file}**")
                                #             paths = list(swagger_data['paths'].keys())[
                                #                 :20]  # Hiển thị 20 paths đầu
                                #             for path in paths:
                                #                 st.write(f"- {path}")
                                #             if len(swagger_data['paths']) > 20:
                                #                 st.write(
                                #                     f"... và {len(swagger_data['paths']) - 20} paths khác")

                                swagger_data, swagger_file = st.session_state.detect_swagger_for_endpoint(
                                    url_for_detect, method_for_detect
                                )

                                if swagger_data:
                                    st.session_state.swagger_data = swagger_data
                                    st.session_state.swagger_file = swagger_file
                                    st.success(
                                        f"Đã detect Swagger thành công từ file: **{swagger_file}**")
                                else:
                                    st.session_state.swagger_data = None
                                    st.session_state.swagger_file = None
                                    st.warning(
                                        "Không match được Swagger nào cho endpoint này")
                                # TỰ ĐỘNG reset field intelligence khi có response mới
                                if "field_intelligence" in st.session_state:
                                    del st.session_state.field_intelligence
                                    st.session_state.show_field_intelligence = False  # Tắt toggle

                        except requests.exceptions.MissingSchema:
                            st.error(
                                "URL không hợp lệ (thiếu http/https). Vui lòng kiểm tra và nhập URL đầy đủ!")
                        except requests.exceptions.RequestException as req_err:
                            st.error(
                                f"Lỗi kết nối hoặc request: {str(req_err)}")
                        except Exception as e:
                            st.error(
                                f"Lỗi không xác định khi gửi request: {str(e)}")
                            import traceback
                            st.code(traceback.format_exc(), language="python")
                # Tabs cho Params, Headers, Body
                editor_tabs = st.tabs(
                    ["Query Params", "Headers", "Body"])

                with editor_tabs[0]:
                    if "query_params" not in st.session_state.editor:
                        st.session_state.editor["query_params"] = {}
                    query_params = st.session_state.editor["query_params"]
                    if query_params:
                        params_df = pd.DataFrame(
                            {"Key": list(query_params.keys()), "Value": list(query_params.values())})
                    else:
                        params_df = pd.DataFrame(columns=["Key", "Value"])
                    edited_params = st.data_editor(
                        params_df, num_rows="dynamic", key=f"params_editor_{st.session_state.editor_version}")
                    new_params = {}
                    for _, row in edited_params.iterrows():
                        key = str(row["Key"]).strip() if pd.notna(
                            row["Key"]) else ""
                        if key:
                            value = str(row["Value"]) if pd.notna(
                                row["Value"]) else ""
                            new_params[key] = value
                    st.session_state.editor["query_params"] = new_params

                with editor_tabs[1]:
                    if "headers" not in st.session_state.editor:
                        st.session_state.editor["headers"] = {}
                    headers = st.session_state.editor["headers"]
                    if headers:
                        headers_df = pd.DataFrame(
                            {"Key": list(headers.keys()), "Value": list(headers.values())})
                    else:
                        headers_df = pd.DataFrame(columns=["Key", "Value"])
                    edited_headers = st.data_editor(
                        headers_df, num_rows="dynamic", key=f"headers_editor_{st.session_state.editor_version}")
                    new_headers = {}
                    for _, row in edited_headers.iterrows():
                        key = str(row["Key"]).strip() if pd.notna(
                            row["Key"]) else ""
                        if key:
                            value = str(row["Value"]) if pd.notna(
                                row["Value"]) else ""
                            new_headers[key] = value
                    st.session_state.editor["headers"] = new_headers

                with editor_tabs[2]:
                    if "body_type" not in st.session_state.editor:
                        st.session_state.editor["body_type"] = "none"
                    if "body_formdata" not in st.session_state.editor:
                        st.session_state.editor["body_formdata"] = {}
                    if "body_urlencoded" not in st.session_state.editor:
                        st.session_state.editor["body_urlencoded"] = {}
                    if "body_raw" not in st.session_state.editor:
                        st.session_state.editor["body_raw"] = ""
                    current_body_type = st.session_state.editor["body_type"]
                    body_options = ["none", "form-data",
                                    "x-www-form-urlencoded", "raw"]
                    body_type = st.radio("Body", options=body_options, index=body_options.index(current_body_type),
                                         horizontal=True, key=f"body_type_radio_{st.session_state.editor_version}")
                    st.session_state.editor["body_type"] = body_type
                    if body_type == "none":
                        st.info("No body")
                    elif body_type == "form-data":
                        st.markdown("**multipart/form-data**")
                        form_data_dict = st.session_state.editor["body_formdata"]
                        if form_data_dict:
                            rows = []
                            for key, item in form_data_dict.items():
                                rows.append({"Key": key, "Value": item.get("value", ""), "Type": item.get(
                                    "type", "Text"), "Description": item.get("desc", "")})
                            form_df = pd.DataFrame(rows)
                        else:
                            form_df = pd.DataFrame(
                                columns=["Key", "Value", "Type", "Description"])
                        edited_form = st.data_editor(form_df, num_rows="dynamic", key=f"form_editor_{st.session_state.editor_version}",
                                                     column_config={
                                                         "Key": st.column_config.TextColumn("Key", required=True),
                                                         "Value": st.column_config.TextColumn("Value"),
                                                         "Type": st.column_config.SelectboxColumn("Type", options=["Text", "File"], required=True),
                                                         "Description": st.column_config.TextColumn("Description")
                        })
                        uploader_container = st.container()
                        new_form = {}
                        with uploader_container:
                            for idx, row in edited_form.iterrows():
                                key = str(row["Key"]).strip()
                                if not key:
                                    continue
                                field_type = row["Type"]
                                desc = row.get("Description", "")
                                if field_type == "Text":
                                    value = str(row["Value"]) if pd.notna(
                                        row["Value"]) else ""
                                    new_form[key] = {"value": value,
                                                     "type": "Text", "desc": desc}
                                else:
                                    st.markdown(
                                        f"**Upload file cho field: `{key}`**")
                                    uploaded_file = st.file_uploader(f"Chọn file cho {key}",
                                                                     key=f"uploader_{st.session_state.editor_version}_{idx}_{key}",
                                                                     label_visibility="collapsed")
                                    if uploaded_file is not None:
                                        file_key = f"uploaded_file_{idx}_{key}"
                                        st.session_state[file_key] = uploaded_file
                                        new_form[key] = {
                                            "value": uploaded_file.name, "type": "File", "desc": desc, "uploaded_file": uploaded_file
                                        }
                                        st.success(
                                            f"✅ Đã chọn: {uploaded_file.name} ({uploaded_file.size} bytes)")
                                    else:
                                        old_item = form_data_dict.get(key, {})
                                        if old_item.get("type") == "File" and "uploaded_file" in old_item:
                                            new_form[key] = old_item
                                            st.info(
                                                f"Đang dùng file đã upload trước: {old_item['value']}")
                                        else:
                                            new_form[key] = {"value": "",
                                                             "type": "File", "desc": desc}
                                            st.warning("Chưa chọn file")
                        st.session_state.editor["body_formdata"] = new_form
                    elif body_type == "x-www-form-urlencoded":
                        st.markdown("**x-www-form-urlencoded**")
                        urlencoded = st.session_state.editor["body_urlencoded"]
                        if urlencoded:
                            urlenc_df = pd.DataFrame(
                                {"Key": list(urlencoded.keys()), "Value": list(urlencoded.values())})
                        else:
                            urlenc_df = pd.DataFrame(columns=["Key", "Value"])
                        edited_urlenc = st.data_editor(
                            urlenc_df, num_rows="dynamic", key=f"urlenc_editor_{st.session_state.editor_version}")
                        new_urlenc = {}
                        for _, row in edited_urlenc.iterrows():
                            key = str(row["Key"]).strip() if pd.notna(
                                row["Key"]) else ""
                            if key:
                                value = str(row["Value"]) if pd.notna(
                                    row["Value"]) else ""
                                new_urlenc[key] = value
                        st.session_state.editor["body_urlencoded"] = new_urlenc
                    elif body_type == "raw":
                        st.markdown("**Raw body**")
                        content_type = st.session_state.editor["headers"].get(
                            "Content-Type", "").lower()
                        lang = "json" if "json" in content_type else "text"
                        st.session_state.editor["body_raw"] = st.text_area("Raw body", value=st.session_state.editor["body_raw"],
                                                                           height=300, key=f"raw_body_{st.session_state.editor_version}")

        st.markdown("---")
        # Container 3: Response Viewer

        if "curl_response" in st.session_state and st.session_state.curl_response is not None:
            with st.container():
                st.markdown("### 3️⃣ API Response")

                # Response metrics
                response = st.session_state.curl_response
                col1, col2, col3 = st.columns(3)
                with col1:
                    status_color = "green" if 200 <= response.status_code < 300 else "orange" if 300 <= response.status_code < 400 else "red"
                    st.markdown(f"""
                    <div style="text-align: center;">
                        <div style="font-size: 18px; color: #FFFFFF;">Status Code</div>
                        <div style="font-size: 40px; font-weight: bold; color: {status_color};">
                            {response.status_code}
                        </div>
                        
                    </div>
                    """, unsafe_allow_html=True)

                with col2:
                    elapsed = response.elapsed.total_seconds()
                    st.metric("Response Time", f"{elapsed:.2f}s")

                with col3:
                    size = len(response.content) if response.content else 0
                    st.metric("Response Size", f"{size:,} bytes")

                # with col4:
                #     content_type = response.headers.get(
                #         'content-type', 'unknown').split(';')[0]
                #     st.metric("Content Type", content_type)

                # Response body tabs
                resp_tabs = st.tabs(
                    ["Formatted JSON", "Raw Response", "Headers"])

                with resp_tabs[0]:
                    if st.session_state.get("is_json_response", False):
                        st.json(st.session_state.curl_response_json,
                                expanded=False)
                    else:
                        st.info("Response không phải JSON format")

                with resp_tabs[1]:
                    st.code(st.session_state.curl_response_json if st.session_state.get(
                        "is_json_response") else str(st.session_state.curl_response_json))

                with resp_tabs[2]:
                    headers_dict = dict(response.headers)
                    st.json(headers_dict, expanded=False)

        st.markdown("---")
        # ==================== CONTAINER 3.5: FIELD INTELLIGENCE EDITOR ====================
        with st.container():
            st.subheader("3.5 Mô tả field cho AI")

            # ========== THÊM PHẦN CHỌN NGUỒN FIELD INTELLIGENCE ==========
            st.markdown("#### 📋 Chọn chiến lược lấy Field Intelligence")

            # Kiểm tra có gì để lấy
            has_swagger = st.session_state.get("swagger_data") is not None
            # Cho phép dùng body ngay cả khi Swagger không có (kể cả body rỗng {})
            body_raw_str = st.session_state.editor.get("body_raw", "")
            body_type = st.session_state.editor.get("body_type", "none")

            has_formdata = bool(st.session_state.editor.get("body_formdata"))
            has_urlencoded = bool(
                st.session_state.editor.get("body_urlencoded"))

            has_body = bool(body_raw_str.strip())
            if body_type == "form-data" and has_formdata:
                has_body = True
            elif body_type == "x-www-form-urlencoded" and has_urlencoded:
                has_body = True
            if not has_body:
                try:
                    body_parsed = json.loads(
                        body_raw_str) if body_raw_str else {}
                    # Nếu parse được dict (kể cả rỗng) vẫn cho phép chọn nguồn body
                    has_body = isinstance(body_parsed, dict)
                except:
                    has_body = False

            has_query = bool(st.session_state.editor.get("query_params"))

            # Tạo options dựa trên có gì
            source_options = []
            source_descriptions = {}

            if has_body:
                source_options.append("Từ Body thực tế (ưu tiên)")
                source_descriptions["Từ Body thực tế (ưu tiên)"] = """
                **ƯU TIÊN BODY THỰC TẾ:**
                - Lấy fields từ body bạn đã nhập trong cURL/editor
                - Nếu có Swagger, bổ sung metadata (required, enum, format)
                - Example values là giá trị thực tế bạn đã dùng
                
                **Phù hợp khi:**
                - API đã thay đổi nhưng Swagger chưa cập nhật
                - Bạn muốn test chính xác với dữ liệu thực tế
                - Swagger không khớp hoặc thiếu fields
                """

            if has_query:
                source_options.append("Từ Query Params")
                source_descriptions["Từ Query Params"] = """
                **QUERY PARAMS:**
                - Lấy danh sách query params bạn nhập ở tab Query Params
                - Dùng cho API không có body (GET/DELETE...)
                """

            if has_swagger:
                source_options.append("Từ Swagger (đầy đủ metadata)")
                source_descriptions["Từ Swagger (đầy đủ metadata)"] = """
                **ƯU TIÊN SWAGGER:**
                - Lấy tất cả fields được định nghĩa trong Swagger
                - Đầy đủ metadata: required, enum, min/max, format, description
                - Example values từ Swagger hoặc body nếu có
                
                **Phù hợp khi:**
                - Swagger đầy đủ và cập nhật
                - Bạn muốn biết tất cả fields có thể có (kể cả optional)
                - Cần validate theo đúng specification
                """

            if has_body and has_swagger:
                source_options.append(
                    "Kết hợp (Swagger metadata + Body values)")
                source_descriptions["Kết hợp (Swagger metadata + Body values)"] = """
                **KẾT HỢP TỐT NHẤT CẢ HAI:**
                - Metadata (required, enum, format) từ Swagger
                - Example values từ body thực tế
                - Thêm cả fields có trong body nhưng không có trong Swagger
                
                **Cho kết quả đầy đủ nhất:**
                - Biết required/optional từ Swagger
                - Có giá trị mẫu thực tế từ body
                - Đầy đủ cả fields định nghĩa và fields thực tế
                """

            if not source_options:
                st.warning(
                    "Chưa có body hoặc Swagger. Hãy send request với body hoặc có Swagger file.")
                field_source = None
                st.session_state.field_intelligence_source = None
            else:
                # Chọn mặc định: Body thực tế nếu có, nếu không thì Swagger
                default_idx = 0 if has_body else (0 if has_swagger else 0)

                # Lấy source cũ để so sánh
                old_source = st.session_state.get("field_intelligence_source")

                # Tạo radio với callback để tự động reload
                field_source = st.radio(
                    "Chọn nguồn để lấy field intelligence:",
                    options=source_options,
                    index=default_idx,
                    key="field_intelligence_source_select"
                )

                # KIỂM TRA NGUỒN CÓ THAY ĐỔI KHÔNG - TỰ ĐỘNG RELOAD
                if field_source != old_source:
                    print(
                        f"DEBUG: Nguồn field intelligence thay đổi: {old_source} -> {field_source}")
                    # Xóa cache field intelligence cũ
                    keys_to_delete = ["field_intelligence", "field_intelligence_edited",
                                      "last_field_intelligence_prompt"]
                    for key in keys_to_delete:
                        if key in st.session_state:
                            del st.session_state[key]

                    # Cập nhật source mới
                    st.session_state.field_intelligence_source = field_source

                    # Hiển thị thông báo
                    st.success(
                        f"🔄 Đã chuyển sang nguồn: {field_source}. Đang reload fields...")

                    # Dùng st.rerun() để reload
                    st.rerun()
                else:
                    # Giữ nguyên source
                    st.session_state.field_intelligence_source = field_source

                # Hiển thị mô tả
                with st.expander("ℹ️ Giải thích chiến lược", expanded=False):
                    st.markdown(source_descriptions.get(
                        field_source, "Không có mô tả"))

                # Thêm lời khuyên
                # if has_body and has_swagger:
                #     st.info("""
                #     **💡 Lời khuyên:**
                #     - **Dùng Body thực tế** nếu bạn muốn test chính xác với data đang dùng
                #     - **Dùng Swagger** nếu muốn biết tất cả fields có thể có và rules
                #     - **Dùng Kết hợp** để có thông tin đầy đủ nhất (recommended)
                #     """)

            # ========== PHẦN CŨ (Toggle bật/tắt) ==========
            col_toggle, col_ai_help = st.columns([1, 1])
            with col_toggle:
                show_field_intelligence = st.toggle(
                    "Bật Field Intelligence",
                    value=st.session_state.get(
                        "show_field_intelligence", False),
                    help="Bật để nhập mô tả business và rule cho từng field",
                    disabled=field_source is None if 'field_source' in locals() else True
                )

                # KIỂM TRA TOGGLE CÓ THAY ĐỔI KHÔNG
                old_toggle_state = st.session_state.get(
                    "show_field_intelligence", False)
                if show_field_intelligence != old_toggle_state:
                    st.session_state.show_field_intelligence = show_field_intelligence
                    if show_field_intelligence:
                        # Bật toggle - reload fields
                        if "field_intelligence" in st.session_state:
                            del st.session_state.field_intelligence
                        st.rerun()

            with col_ai_help:
                ai_help_enabled = st.toggle(
                    "Trợ giúp từ AI",
                    value=st.session_state.get("ai_help_enabled", True),
                    help="AI được phép đoán thêm testcase dựa trên kinh nghiệm của nó",
                    disabled=not show_field_intelligence
                )
                st.session_state.ai_help_enabled = ai_help_enabled

            # Thông tin hướng dẫn
            # if show_field_intelligence and field_source:
            #     st.info(f"""
            #     **📝 Cách sử dụng Field Intelligence:**
            #     - **Nguồn:** {field_source}
            #     - **Ý nghĩa của trường:** Mô tả business ý nghĩa của field
            #     - **Quy tắc validate cho AI:** Luật, validate cho AI
            #     - **Tập hợp giá trị cho phép:** Dành cho các trường enum

            #     **Chỉnh sửa xong, AI sẽ tự dùng khi bạn bấm "Tạo Testcases với AI"**
            #     """)

            # ========== XỬ LÝ KHI BẬT FIELD INTELLIGENCE ==========
            if show_field_intelligence and field_source:
                # Kiểm tra và tạo field_intelligence nếu chưa có
                if not st.session_state.get("field_intelligence"):
                    with st.spinner(f"Đang phân tích fields từ {field_source}..."):
                        # Lấy body example từ editor (JSON/raw/form-data/x-www-form-urlencoded)
                        body_example = None
                        current_body_type = st.session_state.editor.get(
                            "body_type", "none")

                        if current_body_type == "form-data":
                            formdata = st.session_state.editor.get(
                                "body_formdata", {}) or {}
                            body_example = {}
                            for k, item in formdata.items():
                                if not isinstance(item, dict):
                                    body_example[k] = item
                                    continue
                                field_type = item.get("type", "Text")
                                if field_type == "File":
                                    body_example[k] = item.get(
                                        "value") or item.get("filename") or "<file>"
                                else:
                                    body_example[k] = item.get("value", "")

                        elif current_body_type == "x-www-form-urlencoded":
                            body_example = st.session_state.editor.get(
                                "body_urlencoded", {}) or {}

                        else:
                            if st.session_state.editor.get("body_raw"):
                                try:
                                    body_example = json.loads(
                                        st.session_state.editor["body_raw"])
                                except:
                                    body_example = st.session_state.editor.get(
                                        "body_parsed", {})

                        # Xác định source_preference dựa trên lựa chọn
                        if "Body thực tế" in field_source:
                            source_pref = "response"
                        elif "Query Params" in field_source:
                            source_pref = "query_only"
                        elif "Swagger" in field_source and "Kết hợp" not in field_source:
                            source_pref = "swagger"
                        elif "Kết hợp" in field_source:
                            source_pref = "both"
                        else:
                            source_pref = "response"  # default

                        # THÊM: Nếu chọn "Từ Body thực tế", CHỈ lấy từ body
                        if "Body thực tế" in field_source:
                            merged_fields = {}
                            if body_example and isinstance(body_example, dict):
                                for field_name, field_value in body_example.items():
                                    merged_fields[field_name] = create_field_from_value(
                                        field_value)
                                    merged_fields[field_name]["_source"] = "body_only"
                                    # Mặc định là request field
                                    merged_fields[field_name]["_in_request_schema"] = True

                            print(
                                f"DEBUG: Chỉ lấy từ body thực tế: {list(merged_fields.keys())}")
                        elif "Query Params" in field_source:
                            merged_fields = {}
                            qparams = st.session_state.editor.get(
                                "query_params", {}) or {}
                            for qk, qv in qparams.items():
                                merged_fields[f"query.{qk}"] = create_field_from_value(
                                    qv)
                                merged_fields[f"query.{qk}"]["_source"] = "query_only"
                                merged_fields[f"query.{qk}"]["_in_request_schema"] = True
                            print(
                                f"DEBUG: Chỉ lấy từ query params: {list(merged_fields.keys())}")
                        else:
                            # Gọi hàm merge bình thường
                            merged_fields = merge_schema_and_body(
                                swagger_data=st.session_state.get(
                                    "swagger_data"),
                                method=st.session_state.editor["method"].lower(
                                ),
                                url=st.session_state.editor["url"],
                                body_example=body_example,
                                source_preference=source_pref
                            )

                        # Thêm query params vào merged_fields nếu chưa có (fallback cho các source khác)
                        if st.session_state.editor.get("query_params"):
                            qparams = st.session_state.editor.get(
                                "query_params", {}) or {}
                            for qk, qv in qparams.items():
                                key = f"query.{qk}"
                                if key not in merged_fields:
                                    merged_fields[key] = create_field_from_value(
                                        qv)
                                    merged_fields[key]["_source"] = merged_fields[key].get(
                                        "_source", "query_params")
                                    merged_fields[key]["_in_request_schema"] = True

                        # Thêm response fields nếu có (luôn từ response thực tế)
                        if st.session_state.get("is_json_response", False):
                            response_fields = flatten_json(
                                st.session_state.curl_response_json)

                            for path, value in response_fields.items():
                                response_key = f"response.{path}"
                                if response_key not in merged_fields:
                                    # Xác định kiểu từ giá trị
                                    if isinstance(value, bool):
                                        field_type = 'boolean'
                                    elif isinstance(value, (int, float)):
                                        field_type = 'number'
                                    elif isinstance(value, str):
                                        field_type = 'string'
                                    elif isinstance(value, list):
                                        field_type = 'array'
                                    elif isinstance(value, dict):
                                        field_type = 'object'
                                    else:
                                        field_type = 'unknown'

                                    merged_fields[response_key] = {
                                        "type": field_type,
                                        "required": False,
                                        "format": "",
                                        "enum": [],
                                        "min": None,
                                        "max": None,
                                        "example": value,
                                        "description": "",
                                        "ai_hint": ""
                                    }

                        st.session_state.field_intelligence = merged_fields
                        st.session_state.field_intelligence_edited = merged_fields.copy()

                        # Hiển thị thống kê
                        if merged_fields:
                            request_count = sum(1 for path in merged_fields.keys()
                                                if not any(path.startswith(prefix) for prefix
                                                           in ["response", "data.", "result.", "items.", "error."]))
                            response_count = len(merged_fields) - request_count

                            # st.success(f"""
                            # ✅ Đã phân tích được {len(merged_fields)} fields:
                            # - **{request_count} fields** trong request
                            # - **{response_count} fields** trong response

                            # **Nguồn:** {field_source}
                            # """)

                # ========== HIỂN THỊ THÔNG TIN HIỆN TẠI ==========
                if st.session_state.get("field_intelligence"):
                    col_stats, col_reset = st.columns([3, 1])

                    with col_stats:
                        current_count = len(
                            st.session_state.field_intelligence)
                        request_count = sum(1 for path in st.session_state.field_intelligence.keys()
                                            if not any(path.startswith(prefix) for prefix
                                                       in ["response", "data.", "result.", "items.", "error."]))

                        # st.caption(f"📊 Đang dùng: **{field_source}** | {current_count} fields ({request_count} request fields)")

                    with col_reset:
                        if st.button("🔄 Reset Fields", type="secondary", use_container_width=True,
                                     help="Xóa tất cả fields và reload từ đầu"):
                            keys_to_delete = [
                                "field_intelligence", "field_intelligence_edited"]
                            for key in keys_to_delete:
                                if key in st.session_state:
                                    del st.session_state[key]
                            st.rerun()

                # ========== HIỂN THỊ EDITOR ==========
                if st.session_state.get("field_intelligence"):
                    # Tạo DataFrame từ edited data (nếu có), nếu không thì từ gốc
                    if "field_intelligence_edited" not in st.session_state:
                        st.session_state.field_intelligence_edited = st.session_state.field_intelligence.copy()

                    # Chuyển dict thành DataFrame (chuyển enum list thành string)
                    # Trong phần tạo field_list
                    field_list = []
                    for path, data in st.session_state.field_intelligence_edited.items():
                        row = {"Path": path}

                        # ========== LOGIC TỔNG QUÁT ==========
                        # 1. Kiểm tra metadata từ merge_schema_and_body
                        if "_in_request_schema" in data:
                            # Dùng metadata từ hàm merge
                            is_response_field = not data["_in_request_schema"]
                        else:
                            # 2. Fallback: phân tích từ path
                            # Lấy field base (loại bỏ array index và nested)
                            field_base = path.split('.')[0].split('[')[0]

                            # 3. Lấy tất cả request schemas từ Swagger (nếu có)
                            request_schema_fields = set()
                            if st.session_state.get("swagger_data"):
                                # Tìm schema cho endpoint hiện tại
                                schema_name = find_request_schema_for_endpoint(
                                    st.session_state.swagger_data,
                                    st.session_state.editor["method"].lower(),
                                    st.session_state.editor["url"]
                                )

                                if schema_name and schema_name != "inline_schema":
                                    request_schema_fields = get_all_fields_from_schema(
                                        st.session_state.swagger_data,
                                        schema_name
                                    )

                            # 4. Phân loại:
                            #    - Field base có trong request schema → REQUEST
                            #    - Ngược lại → RESPONSE
                            is_response_field = field_base not in request_schema_fields

                            # Debug
                            if request_schema_fields:
                                print(
                                    f"DEBUG: Field '{path}' -> base='{field_base}' -> in schema: {field_base in request_schema_fields}")

                        row["_is_response"] = is_response_field
                        row["_source"] = data.get("_source", "")

                        # Debug: in ra phân loại
                        if "message" in path or path in ["data", "count", "reason"]:
                            print(
                                f"DEBUG: '{path}' -> {'RESPONSE' if is_response_field else 'REQUEST'}")

                        # Tạo bản sao để không ảnh hưởng dữ liệu gốc
                        data_copy = data.copy()

                        # Chuyển enum list thành string
                        if "enum" in data_copy and isinstance(data_copy["enum"], list):
                            data_copy["enum"] = ", ".join(
                                str(v) for v in data_copy["enum"])

                        # Chuyển None thành empty string
                        for key in data_copy:
                            if data_copy[key] is None:
                                data_copy[key] = ""

                        row.update(data_copy)
                        field_list.append(row)

                    if field_list:
                        # Phân loại theo nguồn
                        request_fields, query_fields, response_fields = [], [], []
                        for f in field_list:
                            src = f.get("_source", "")
                            if src == "query_only" or str(f.get("Path", "")).startswith("query."):
                                query_fields.append(f)
                            elif f.get("_is_response"):
                                response_fields.append(f)
                            else:
                                request_fields.append(f)

                        # Tạo tabs cho các loại field
                        tab_request, tab_query, tab_response = st.tabs(
                            ["Các trường trong body", "Query Params", "Các trường trong response"])

                        with tab_request:
                            if request_fields:
                                request_df = pd.DataFrame(request_fields)
                                # Xóa cột debug
                                for drop_col in ["_is_response", "_source"]:
                                    if drop_col in request_df.columns:
                                        request_df = request_df.drop(
                                            columns=[drop_col])

                                edited_request_df = st.data_editor(
                                    request_df,
                                    column_config={
                                        "Path": st.column_config.TextColumn("Tên trường", disabled=True),
                                        "type": st.column_config.TextColumn("Kiểu dữ liệu", disabled=True),
                                        "required": st.column_config.CheckboxColumn("Bắt buộc", default=False),
                                        "enum": st.column_config.TextColumn("Tập hợp các giá trị cho phép"),
                                        "min": st.column_config.NumberColumn("Min"),
                                        "max": st.column_config.NumberColumn("Max"),
                                        "example": st.column_config.TextColumn("Ví dụ"),
                                        "description": st.column_config.TextColumn(
                                            "Ý nghĩa của trường",
                                            help="Mô tả ý nghĩa nghiệp vụ của trường này"
                                        ),
                                        "ai_hint": st.column_config.TextColumn(
                                            "Quy tắc validate cho AI",
                                            help="Rule, constraint, validation cho AI"
                                        )
                                    },
                                    column_order=["Path", "type", "required", "enum",
                                                  "min", "max", "example", "description", "ai_hint"],
                                    num_rows="fixed",
                                    use_container_width=True,
                                    hide_index=True,
                                    key="request_fields_editor_fixed"
                                )

                                # Nút để lưu thay đổi
                                col_save, col_reset_req = st.columns(2)
                                with col_save:
                                    if st.button("💾 Lưu thay đổi Request Fields", type="primary", use_container_width=True,
                                                 key="save_request_fields"):
                                        updated_count = 0
                                        errors = []

                                        try:
                                            for _, row in edited_request_df.iterrows():
                                                path = row["Path"]
                                                if path in st.session_state.field_intelligence_edited:
                                                    # Parse enum từ string về list
                                                    enum_str = str(row["enum"]) if pd.notna(
                                                        row["enum"]) else ""
                                                    enum_list = [
                                                        e.strip() for e in enum_str.split(",") if e.strip()]

                                                    # Validate min/max nếu có
                                                    min_val = row["min"] if pd.notna(
                                                        row["min"]) else None
                                                    max_val = row["max"] if pd.notna(
                                                        row["max"]) else None
                                                    if min_val is not None and max_val is not None and min_val > max_val:
                                                        errors.append(
                                                            f"{path}: Min ({min_val}) > Max ({max_val})")
                                                        continue

                                                    st.session_state.field_intelligence_edited[path].update({
                                                        "required": bool(row["required"]),
                                                        "format": str(row["format"]) if pd.notna(row["format"]) else "",
                                                        "enum": enum_list,
                                                        "min": min_val,
                                                        "max": max_val,
                                                        "description": str(row["description"]) if pd.notna(row["description"]) else "",
                                                        "ai_hint": str(row["ai_hint"]) if pd.notna(row["ai_hint"]) else ""
                                                    })
                                                    updated_count += 1

                                            # Hiển thị kết quả
                                            if errors:
                                                st.error(
                                                    f"❌ Lỗi: {'; '.join(errors)}")
                                            else:
                                                st.success(
                                                    f"✅ Đã lưu {updated_count} request fields")
                                                # Tự động refresh sau 1 giây
                                                time.sleep(1)
                                                st.rerun()

                                        except Exception as e:
                                            st.error(
                                                f"❌ Lỗi hệ thống: {str(e)}")

                                with col_reset_req:
                                    if st.button("↩️ Hoàn tác Request Fields", type="secondary", use_container_width=True):
                                        # Reset về giá trị gốc
                                        st.session_state.field_intelligence_edited = st.session_state.field_intelligence.copy()
                                        st.success(
                                            "✅ Đã hoàn tác về giá trị gốc")
                                        time.sleep(1)
                                        st.rerun()

                                st.caption(
                                    "💡 Chỉnh sửa xong, bấm 'Lưu thay đổi' để lưu. AI sẽ dùng khi bạn gen testcase.")
                            else:
                                st.info(
                                    "Chưa có request fields. Hãy send request với body để phân tích.")

                        with tab_query:
                            if query_fields:
                                query_df = pd.DataFrame(query_fields)
                                for drop_col in ["_is_response", "_source"]:
                                    if drop_col in query_df.columns:
                                        query_df = query_df.drop(
                                            columns=[drop_col])

                                edited_query_df = st.data_editor(
                                    query_df,
                                    column_config={
                                        "Path": st.column_config.TextColumn("Query param", disabled=True),
                                        "type": st.column_config.TextColumn("Kiểu", disabled=True),
                                        "required": st.column_config.CheckboxColumn("Bắt buộc", default=False),
                                        "example": st.column_config.TextColumn("Ví dụ"),
                                        "description": st.column_config.TextColumn(
                                            "Ý nghĩa",
                                            help="Mô tả nghiệp vụ của query param"
                                        ),
                                        "ai_hint": st.column_config.TextColumn(
                                            "Quy tắc cho AI",
                                            help="Rule/validate cho query param"
                                        )
                                    },
                                    column_order=[
                                        "Path", "type", "required", "example", "description", "ai_hint"],
                                    num_rows="fixed",
                                    use_container_width=True,
                                    hide_index=True,
                                    key="query_fields_editor_fixed"
                                )

                                col_save_q, col_reset_q = st.columns(2)
                                with col_save_q:
                                    if st.button("💾 Lưu thay đổi Query Params", type="secondary", use_container_width=True):
                                        for _, row in edited_query_df.iterrows():
                                            path = row["Path"]
                                            if path in st.session_state.field_intelligence_edited:
                                                st.session_state.field_intelligence_edited[path].update({
                                                    "required": bool(row.get("required", False)),
                                                    "example": row.get("example", ""),
                                                    "description": str(row.get("description", "")) if pd.notna(row.get("description", "")) else "",
                                                    "ai_hint": str(row.get("ai_hint", "")) if pd.notna(row.get("ai_hint", "")) else ""
                                                })
                                        st.success(
                                            "✅ Đã lưu thay đổi query params")
                                        time.sleep(1)
                                        st.rerun()

                                with col_reset_q:
                                    if st.button("↩️ Hoàn tác Query Params", type="secondary", use_container_width=True):
                                        st.session_state.field_intelligence_edited = st.session_state.field_intelligence.copy()
                                        st.success(
                                            "✅ Đã hoàn tác về giá trị gốc")
                                        time.sleep(1)
                                        st.rerun()
                            else:
                                st.info("Không có query params nào được nhập.")

                        with tab_response:
                            if response_fields:
                                response_df = pd.DataFrame(response_fields)
                                # Xóa cột debug
                                for drop_col in ["_is_response", "_source"]:
                                    if drop_col in response_df.columns:
                                        response_df = response_df.drop(
                                            columns=[drop_col])

                                edited_response_df = st.data_editor(
                                    response_df,
                                    column_config={
                                        "Path": st.column_config.TextColumn("Tên trường", disabled=True),
                                        "type": st.column_config.TextColumn("Loại", disabled=True),
                                        "example": st.column_config.TextColumn("Ví dụ", disabled=True),
                                        "description": st.column_config.TextColumn(
                                            "Ý nghĩa của trường",
                                            help="Ý nghĩa của field trong response"
                                        ),
                                        "ai_hint": st.column_config.TextColumn(
                                            "Quy tắc validate cho AI",
                                            help="Rule để validate response field"
                                        )
                                    },
                                    column_order=[
                                        "Path", "type", "example", "description", "ai_hint"],
                                    num_rows="fixed",
                                    use_container_width=True,
                                    hide_index=True,
                                    key="response_fields_editor_fixed"
                                )

                                # Nút để lưu thay đổi
                                col_save2, col_reset2 = st.columns(2)
                                with col_save2:
                                    if st.button("💾 Lưu thay đổi Response Fields", type="secondary", use_container_width=True):
                                        for _, row in edited_response_df.iterrows():
                                            path = row["Path"]
                                            if path in st.session_state.field_intelligence_edited:
                                                st.session_state.field_intelligence_edited[path].update({
                                                    "description": str(row["description"]) if pd.notna(row["description"]) else "",
                                                    "ai_hint": str(row["ai_hint"]) if pd.notna(row["ai_hint"]) else ""
                                                })
                                        st.success(
                                            "✅ Đã lưu thay đổi response fields")
                                        time.sleep(1)
                                        st.rerun()

                                with col_reset2:
                                    if st.button("↩️ Hoàn tác Response Fields", type="secondary", use_container_width=True):
                                        # Reset về giá trị gốc
                                        st.session_state.field_intelligence_edited = st.session_state.field_intelligence.copy()
                                        st.success(
                                            "✅ Đã hoàn tác về giá trị gốc")
                                        time.sleep(1)
                                        st.rerun()
                            else:
                                st.info(
                                    "Chưa có response fields. Hãy send request để nhận response.")

                    else:
                        st.info(
                            "Chưa có field intelligence. Hãy send request trước.")
                else:
                    st.info("Bật toggle và send request để phân tích fields.")

                # Phần upload field config (tùy chọn)
                # uploaded_field_config = st.file_uploader(
                #     "📁 Upload Field Intelligence Config (JSON) - Tùy chọn",
                #     type=["json"],
                #     help="Upload file config field intelligence đã lưu trước đó",
                #     key="field_config_uploader"
                # )

                # if uploaded_field_config:
                #     try:
                #         field_config = json.loads(uploaded_field_config.read())
                #         if "fields" in field_config:
                #             st.session_state.field_intelligence = field_config["fields"]
                #             st.session_state.field_intelligence_edited = field_config["fields"].copy()
                #             st.success(f"Đã load {len(field_config['fields'])} fields từ config file")
                #             st.rerun()
                #     except Exception as e:
                #         st.error(f"Lỗi khi đọc file config: {e}")
            st.markdown("---")
        # ==================== CONTAINER 4: AI TESTCASE GENERATION ====================
        with st.container():
            st.markdown("### 4️⃣ AI Testcase Generation")

            # Swagger detection info
            # if st.session_state.get("swagger_data"):
            #     st.success(
            #         f"🟢 **Swagger detected:** {st.session_state.get('swagger_file', 'Unknown')}")
            # else:
            #     st.info(
            #         "🔵 Không có Swagger → AI sinh dựa trên request/response thực tế")

            # Xác định mode AI
            use_field_intelligence = st.session_state.get(
                "show_field_intelligence", False)
            ai_help_enabled = st.session_state.get("ai_help_enabled", True)

            # Hiển thị thông báo mode
            if use_field_intelligence:
                if ai_help_enabled:
                    st.success(
                        " **Mode: Field Intelligence + AI Help** - AI dùng mô tả của bạn và được đoán thêm")
                else:
                    st.warning(
                        " **Mode: Field Intelligence Only** - AI CHỈ dùng mô tả của bạn, không đoán thêm")
            else:
                st.info(
                    " **Mode: AI Guessing** - Không có Field Intelligence, AI phải đoán request body")

            # Generation options
            col_gen, col_config = st.columns([2, 1])

            with col_gen:
                st.markdown("#### Chọn chiến lược sinh testcase")

                # Hàm dự đoán số testcase cải tiến (bao gồm headers, security, edge cases)
                def predict_testcase_count(field_intelligence, request_info=None, response_info=None, has_swagger=False):
                    """Dự đoán số testcase có thể sinh dựa trên nhiều yếu tố"""

                    base_testcases = 0
                    detailed_breakdown = {}

                    # 1. BASE TESTCASES (luôn có)
                    base_testcases += 5  # Positive basic, 404, 500, timeout, schema validation
                    detailed_breakdown["Base Cases"] = 5

                    # 2. FIELD INTELLIGENCE BASED
                    field_based_cases = 0
                    if field_intelligence:
                        request_fields = {}
                        for path, data in field_intelligence.items():
                            if not any(prefix in path.lower() for prefix in ["response", "data.", "result.", "items.", "error"]):
                                request_fields[path] = data

                        field_details = {
                            "required_fields": [],
                            "enum_fields": [],
                            "min_max_fields": [],
                            "format_fields": [],
                            "validation_fields": []
                        }

                        for path, data in request_fields.items():
                            # Required fields
                            if data.get('required', False):
                                field_details["required_fields"].append(path)
                                field_based_cases += 2  # Present + Missing

                            # Enum fields
                            if data.get('enum') and len(data['enum']) > 0:
                                field_details["enum_fields"].append(path)
                                field_based_cases += 3  # Valid enum + Invalid enum + Empty

                            # Min/Max fields
                            if data.get('min') is not None or data.get('max') is not None:
                                field_details["min_max_fields"].append(path)
                                field_based_cases += 3  # Below min + Above max + Boundary

                            # Format fields
                            if data.get('format'):
                                field_details["format_fields"].append(path)
                                field_based_cases += 2  # Valid format + Invalid format

                            # Các validation khác từ AI Hint
                            if data.get('ai_hint'):
                                field_details["validation_fields"].append(path)
                                field_based_cases += 2  # Extra validation từ hint

                        # Edge cases từ multiple fields
                        if len(request_fields) >= 2:
                            field_based_cases += 3  # Multiple missing, conflicting values

                        if field_based_cases > 0:
                            detailed_breakdown["Field Intelligence"] = field_based_cases
                            detailed_breakdown["field_details"] = field_details

                    base_testcases += field_based_cases

                    # 3. HEADER CASES - CHỈ TEST AUTH HEADERS QUAN TRỌNG
                    header_cases = 0
                    header_details = []

                    if request_info and 'headers' in request_info:
                        headers = request_info['headers']

                        # DEBUG: In ra số headers
                        # print(f"📊 DEBUG: Có {len(headers)} headers")

                        # CHỈ QUAN TÂM ĐẾN AUTH HEADERS
                        auth_patterns = {
                            'authorization': ['Missing', 'Invalid format', 'Expired'],
                            'authentication': ['Missing', 'Invalid format', 'Expired', 'Invalid hash', 'Invalid nonce'],
                            'token': ['Missing', 'Invalid', 'Expired'],
                            'bearer': ['Missing', 'Invalid format'],
                            'api-key': ['Missing', 'Invalid'],
                            'jwt': ['Missing', 'Invalid']
                        }

                        # Tìm auth headers
                        auth_headers_found = []
                        for header_key in headers.keys():
                            lower_key = header_key.lower()

                            # CHỈ kiểm tra auth patterns
                            for auth_pattern in auth_patterns.keys():
                                if auth_pattern in lower_key:
                                    auth_headers_found.append({
                                        'header': header_key,
                                        'pattern': auth_pattern
                                    })
                                    break

                        # print(
                        #     f"📊 DEBUG: Tìm thấy {len(auth_headers_found)} auth headers")

                        # CHỈ test tối đa 1 auth header
                        if auth_headers_found:
                            # Lấy cái đầu tiên
                            auth_info = auth_headers_found[0]
                            auth_header = auth_info['header']
                            pattern = auth_info['pattern']

                            # CHỈ 3-4 testcases cho auth
                            cases = auth_patterns.get(
                                pattern, ['Missing', 'Invalid'])
                            header_cases = len(cases)

                            header_details.append({
                                'header': auth_header,
                                'type': 'Authentication',
                                'cases': cases,
                                'count': header_cases
                            })

                            # print(
                            #     f"📊 DEBUG: Sinh {header_cases} testcases cho header '{auth_header}'")
                        else:
                            # Không có auth header → 1 testcase chung
                            header_cases = 1
                            header_details.append({
                                'header': 'General Headers',
                                'type': 'General',
                                'cases': ['Missing authentication'],
                                'count': 1
                            })
                            print(
                                "📊 DEBUG: Không có auth header, sinh 1 testcase chung")

                        # GIỚI HẠN CỨNG: Tối đa 4 testcases cho headers
                        header_cases = min(header_cases, 4)

                    base_testcases += header_cases
                    if header_cases > 0:
                        detailed_breakdown["Header Cases"] = header_cases
                        detailed_breakdown["header_details"] = header_details

                    # 4. METHOD SPECIFIC CASES
                    method_cases = 0
                    if request_info and 'method' in request_info:
                        method = request_info['method'].upper()
                        method_specific = {
                            'GET': ['Invalid query params', 'Pagination', 'Filtering', 'Sorting'],
                            'POST': ['Duplicate creation', 'Partial update', 'Large payload'],
                            'PUT': ['Partial update', 'Non-existent ID', 'Concurrent update'],
                            'PATCH': ['Invalid patch format', 'Conflicting patches'],
                            'DELETE': ['Non-existent ID', 'Already deleted', 'Cascade delete']
                        }

                        if method in method_specific:
                            method_cases += len(method_specific[method])
                            detailed_breakdown["Method Specific"] = {
                                'method': method,
                                'cases': method_specific[method],
                                'count': len(method_specific[method])
                            }

                    base_testcases += method_cases

                    # 5. SECURITY CASES
                    # SQLi, XSS, CSRF, IDOR, Rate limit, etc.
                    security_cases = 8
                    detailed_breakdown["Security Cases"] = security_cases
                    base_testcases += security_cases

                    # 6. BUSINESS LOGIC CASES (từ description)
                    business_cases = 0
                    if field_intelligence:
                        unique_descriptions = set()
                        for data in field_intelligence.values():
                            if data.get('description'):
                                desc = data['description'].lower()
                                # Phát hiện business logic từ description
                                if any(word in desc for word in ['unique', 'duplicate', 'trùng']):
                                    business_cases += 2
                                if any(word in desc for word in ['maximum', 'minimum', 'limit']):
                                    business_cases += 2
                                if any(word in desc for word in ['format', 'pattern', 'regex']):
                                    business_cases += 2

                        # Thêm case cho business rule phổ biến
                        business_cases += 3  # State transition, dependency, workflow

                        if business_cases > 0:
                            detailed_breakdown["Business Logic"] = business_cases
                        base_testcases += business_cases

                    # 7. SWAGGER BASED (nếu có)
                    if has_swagger:
                        # Schema validation, parameter types, etc.
                        swagger_cases = 5
                        detailed_breakdown["Swagger Based"] = swagger_cases
                        base_testcases += swagger_cases

                    # 8. RESPONSE BASED
                    if response_info and 'response_json' in response_info:
                        response = response_info['response_json']
                        if isinstance(response, dict):
                            # Phân tích response structure
                            response_cases = 3  # Empty response, error response, partial response
                            if 'data' in response:
                                response_cases += 2  # Data validation
                            if 'pagination' in str(response).lower():
                                response_cases += 3  # Pagination cases

                            if response_cases > 0:
                                detailed_breakdown["Response Based"] = response_cases
                            base_testcases += response_cases

                    # 9. EDGE CASES
                    # Unicode, large data, special chars, timezone, etc.
                    edge_cases = 6
                    detailed_breakdown["Edge Cases"] = edge_cases
                    base_testcases += edge_cases

                    # Điều chỉnh tổng số
                    # Bỏ giới hạn trên để không khóa số lượng testcase dự đoán
                    total = max(15, base_testcases)

                    return int(total), detailed_breakdown

                # Tính toán số testcase dự đoán với breakdown chi tiết
                predicted_testcases = 25  # Mặc định
                breakdown = {}

                # Lấy thông tin request hiện tại
                request_info_for_prediction = None
                response_info_for_prediction = None

                if 'editor' in st.session_state:
                    request_info_for_prediction = {
                        'method': st.session_state.editor.get("method", "GET"),
                        'headers': st.session_state.editor.get("headers", {}),
                        'url': st.session_state.editor.get("url", "")
                    }

                if 'curl_response_json' in st.session_state:
                    response_info_for_prediction = {
                        'response_json': st.session_state.get("curl_response_json", {})
                    }

                has_swagger = st.session_state.get("swagger_data") is not None

                if st.session_state.get("show_field_intelligence") and st.session_state.get("field_intelligence_edited"):
                    predicted_testcases, breakdown = predict_testcase_count(
                        field_intelligence=st.session_state.field_intelligence_edited,
                        request_info=request_info_for_prediction,
                        response_info=response_info_for_prediction,
                        has_swagger=has_swagger
                    )
                else:
                    # Dự đoán khi không có Field Intelligence
                    predicted_testcases, breakdown = predict_testcase_count(
                        field_intelligence=None,
                        request_info=request_info_for_prediction,
                        response_info=response_info_for_prediction,
                        has_swagger=has_swagger
                    )

                # Mặc định "Toàn bộ" sẽ vượt mức dự đoán để bao phủ thêm
                full_generation_target = max(
                    int(predicted_testcases * 1.5),
                    predicted_testcases + 20,
                    65
                )

                # Tạo options với số testcase dự đoán
                gen_options_with_count = [
                    f"Batch 1: Positive + Validation cơ bản (Nhanh nhất) [~{min(25, predicted_testcases)} cases]",
                    f"Toàn bộ: Bao quát đầy đủ các trường hợp [~{full_generation_target} cases]",
                    "Tùy chỉnh số lượng"
                ]

                gen_option = st.radio(
                    "Chọn chiến lược sinh testcase:",
                    gen_options_with_count,
                    index=1
                )

                if "Tùy chỉnh" in gen_option:
                    slider_max = max(300, int(full_generation_target * 2))
                    target_total = st.slider(
                        "Số testcase muốn sinh", 65, slider_max, full_generation_target, 5)
                    st.caption(
                        f"💡 Gợi ý: Dự đoán ~{predicted_testcases}, đang đề xuất ~{full_generation_target} để bao quát rộng hơn")
                else:
                    if "Batch 1" in gen_option:
                        target_total = min(25, predicted_testcases)
                        st.info(
                            f"📦 **Batch 1 sẽ sinh:** {target_total} testcase cơ bản nhất")
                    else:
                        target_total = full_generation_target

                        # Hiển thị breakdown chi tiết
                        with st.expander("📊 Debug testcase sẽ sinh", expanded=False):
                            st.markdown("**Dự đoán dựa trên phân tích:**")

                            # Hiển thị breakdown
                            total_sum = 0
                            cols = st.columns(2)
                            col_idx = 0

                            for category, count in breakdown.items():
                                if isinstance(count, (int, float)) and category not in ["field_details", "header_details", "Method Specific"]:
                                    total_sum += count
                                    with cols[col_idx % 2]:
                                        st.metric(category, count)
                                    col_idx += 1

                            st.markdown(
                                f"**Tổng dự đoán:** ~{predicted_testcases} testcases")

                            # Hiển thị chi tiết headers
                            if "header_details" in breakdown and breakdown["header_details"]:
                                st.markdown("---")
                                st.markdown("**🔐 Header testcases:**")
                                for header_info in breakdown["header_details"]:
                                    if isinstance(header_info, dict):
                                        header_name = header_info.get(
                                            'header', 'Unknown')
                                        case_count = header_info.get(
                                            'count', 0)
                                        cases = header_info.get('cases', [])
                                        st.markdown(
                                            f"- `{header_name}`: {case_count} cases")
                                        if cases and len(cases) > 0:
                                            st.caption(
                                                f"  Types: {', '.join(cases[:3])}{'...' if len(cases) > 3 else ''}")

                            # Hiển thị chi tiết fields nếu có
                            if "field_details" in breakdown and breakdown["field_details"]:
                                st.markdown("---")
                                field_details = breakdown["field_details"]
                                st.markdown("**📝 Field testcases:**")

                                col_f1, col_f2 = st.columns(2)
                                with col_f1:
                                    if field_details.get("required_fields"):
                                        count = len(
                                            field_details['required_fields'])
                                        st.markdown(
                                            f"✅ Required fields: {count}")
                                        st.caption(
                                            f"  → {count*2} testcases (present/missing)")

                                    if field_details.get("enum_fields"):
                                        count = len(
                                            field_details['enum_fields'])
                                        st.markdown(f"📊 Enum fields: {count}")
                                        st.caption(f"  → {count*3} testcases")

                                with col_f2:
                                    if field_details.get("min_max_fields"):
                                        count = len(
                                            field_details['min_max_fields'])
                                        st.markdown(f"📈 Range fields: {count}")
                                        st.caption(f"  → {count*3} testcases")

                                    if field_details.get("format_fields"):
                                        count = len(
                                            field_details['format_fields'])
                                        st.markdown(
                                            f"🎨 Format fields: {count}")
                                        st.caption(f"  → {count*2} testcases")

                                # Hiển thị method specific
                                if "Method Specific" in breakdown and breakdown["Method Specific"]:
                                    st.markdown("---")
                                    method_info = breakdown["Method Specific"]
                                    if isinstance(method_info, dict):
                                        method = method_info.get('method', '')
                                        count = method_info.get('count', 0)
                                        cases = method_info.get('cases', [])
                                        st.markdown(
                                            f"**⚡ Method `{method}` specific:** {count} cases")
                                        if cases:
                                            st.caption(
                                                f"  Includes: {', '.join(cases)}")

                                # Phân loại testcase
                                st.markdown("---")
                                st.markdown("**🎯 Phân loại chính:**")
                                col_c1, col_c2, col_c3 = st.columns(3)
                                with col_c1:
                                    st.markdown("✅ **Positive**")
                                    st.caption(
                                        "- Happy path\n- Valid data\n- Success response")

                                with col_c2:
                                    st.markdown("⚠️ **Negative**")
                                    st.caption(
                                        "- Invalid data\n- Missing fields\n- Wrong headers")

                                with col_c3:
                                    st.markdown("🔒 **Security/Edge**")
                                    st.caption(
                                        "- Auth/Token\n- SQLi/XSS\n- Edge cases")

                            st.session_state.suggested_total = target_total

                    # Hiển thị mode AI đang dùng
                    use_field_intelligence = st.session_state.get(
                        "show_field_intelligence", False)
                    ai_help_enabled = st.session_state.get(
                        "ai_help_enabled", True)

                    # Hiển thị thông tin ngắn gọn về dự đoán
                    if breakdown:
                        # Đếm header cases
                        header_count = breakdown.get("Header Cases", 0)
                        security_count = breakdown.get("Security Cases", 0)
                        field_count = breakdown.get("Field Intelligence", 0)

                        # Tạo thông báo ngắn
                        summary_parts = []
                        if header_count > 0:
                            summary_parts.append(
                                f"{header_count} header cases")
                        if security_count > 0:
                            summary_parts.append(
                                f"{security_count} security cases")
                        if field_count > 0:
                            summary_parts.append(f"{field_count} field cases")
                        if breakdown.get("Edge Cases", 0) > 0:
                            summary_parts.append(
                                f"{breakdown['Edge Cases']} edge cases")

                        # if summary_parts:
                        #     st.caption(f"📋 Dự kiến: {', '.join(summary_parts)}")

                    if use_field_intelligence:
                        request_fields_count = 0
                        if "field_intelligence_edited" in st.session_state:
                            for path in st.session_state.field_intelligence_edited.keys():
                                if not any(prefix in path.lower() for prefix in ["response", "data.", "result.", "items.", "error"]):
                                    request_fields_count += 1

                        # if ai_help_enabled:
                        #     st.success(
                        #         f"🤖 **AI Mode**: Field Intelligence + AI Help")
                        # else:
                        #     st.warning(
                        #         f"🔒 **AI Mode**: Field Intelligence Only - Strict")
                    else:
                        st.warning(
                            "⚠️ **AI Mode**: Guessing - Sẽ cover headers, security, edge cases")

                    if st.button("Tạo Testcases với AI", type="primary", use_container_width=True):
                        if "curl_response" not in st.session_state:
                            st.warning(
                                "Vui lòng bấm **Send** trước để có response thực tế!")
                            st.stop()

                        # Định nghĩa request_info và response_info TRƯỚC
                        body_raw = st.session_state.editor.get("body_raw", "")
                        body_parsed = None
                        if body_raw:
                            try:
                                body_parsed = json.loads(body_raw)
                            except:
                                body_parsed = body_raw

                        request_info = {
                            "method": st.session_state.editor["method"],
                            "url": st.session_state.editor["url"],
                            "headers": st.session_state.editor["headers"],
                            "body_raw": body_raw,
                            "body_parsed": body_parsed
                        }
                        response_info = {
                            "status_code": st.session_state.response_status_code,
                            "response_json": st.session_state.curl_response_json
                        }

                        # Xác định Field Intelligence sử dụng
                        request_fields = None
                        if use_field_intelligence and "field_intelligence_edited" in st.session_state:
                            # Chỉ lấy request fields (bỏ response fields)
                            request_fields = {}
                            for path, data in st.session_state.field_intelligence_edited.items():
                                if not any(prefix in path.lower() for prefix in ["response", "data.", "result.", "items.", "error"]):
                                    request_fields[path] = data

                        # Xây dựng thông báo mode
                        mode_info = ""
                        if use_field_intelligence:
                            if ai_help_enabled:
                                mode_info = "✅ **AI HELP ENABLED**: Sử dụng Field Intelligence của bạn + AI có thể đề xuất thêm DỰA TRÊN rules của bạn\n"
                            else:
                                mode_info = "🚫 **STRICT MODE**: CHỈ dùng Field Intelligence của bạn, KHÔNG đề xuất thêm\n"
                        else:
                            mode_info = "⚠️ **GUESSING MODE**: Không có Field Intelligence, AI phải đoán request body\n"

                        # Trong phần xử lý batch:
                        if "Batch 1" in gen_option:
                            batches = [
                                (target_total, "Positive cases + Validation cơ bản + Missing required fields")
                            ]
                            st.info(
                                f"⏱️ **Đang sinh Batch 1:** {target_total} testcase cơ bản nhất")
                        else:
                            num_batches = max(1, (target_total - 1) // 25 + 1)
                            batches = []
                            remaining = target_total
                            for i in range(num_batches):
                                size = min(25, remaining)
                                if i == 0:
                                    focus = "Positive cases + Validation cơ bản + Missing required fields"
                                elif i == num_batches - 1:
                                    focus = "Negative nâng cao + Edge cases + Security + Các case sáng tạo"
                                else:
                                    focus = "Negative cases + Boundary values + Invalid formats"

                                batches.append((size, focus))
                                remaining -= size

                            # Hiển thị kế hoạch batch
                            with st.expander("📋 Kế hoạch sinh testcase", expanded=False):
                                st.markdown(
                                    f"**Tổng cộng:** {target_total} testcase trong {len(batches)} batch")
                                for i, (size, focus) in enumerate(batches):
                                    batch_num = i + 1
                                    if batch_num == 1:
                                        batch_name = "Batch 1: Positive & Basic"
                                    elif batch_num == len(batches):
                                        batch_name = f"Batch {batch_num}: Advanced & Edge"
                                    else:
                                        batch_name = f"Batch {batch_num}: Negative & Validation"

                                    st.markdown(
                                        f"**{batch_name}:** {size} testcase")
                                    st.caption(f"  Focus: {focus}")

                        # Lấy API key và model
                        selected_model_name = st.session_state.get(
                            "ai_model_select", "Gemini 2.5 Pro (Ổn định)")
                        if "Grok" in selected_model_name:
                            api_key = st.secrets.get("XAI_API_KEY")
                            model = "grok-beta"
                        elif "Gemini 3 Pro Preview" in selected_model_name:
                            api_key = st.secrets.get("GEMINI_API_KEY")
                            model = "gemini-3-pro-preview"
                        elif "Gemini 3 Flash Preview" in selected_model_name:
                            api_key = st.secrets.get("GEMINI_API_KEY")
                            model = "gemini-3-flash-preview"
                        elif "Deep Research Pro Preview" in selected_model_name:
                            api_key = st.secrets.get("GEMINI_API_KEY")
                            model = "deep-research-pro-preview-12-2025"
                        elif "Gemini 2.5 Pro" in selected_model_name:
                            api_key = st.secrets.get("GEMINI_API_KEY")
                            model = "gemini-2.5-pro"
                        else:
                            api_key = st.secrets.get("OPENAI_API_KEY")
                            model = "gpt-4o"

                        if not api_key:
                            st.error(
                                f"Không tìm thấy API key cho model {selected_model_name}")
                            st.stop()

                        all_testcases = []  # <-- KHỞI TẠO DANH SÁCH RỖNG Ở ĐÂY

                        for batch_idx, (batch_size, focus) in enumerate(batches):
                            st.markdown(
                                f"### Đang sinh batch {batch_idx + 1}/{len(batches)} — {focus} (~{batch_size} case)")

                            # Xây dựng enhanced_prompt
                            enhanced_prompt = f"""
        {mode_info}
        Bạn là chuyên gia QA API chuyên nghiệp. Hãy sinh testcase chất lượng cực cao cho endpoint sau:
        Endpoint: {request_info['method'].upper()} {request_info['url']}
        Request mẫu: {json.dumps(request_info.get('body_parsed') or {}, ensure_ascii=False, indent=2)}
        Response mẫu (status {response_info['status_code']}): {json.dumps(response_info['response_json'], ensure_ascii=False, indent=2)}
        Tập trung batch này vào: {focus}
        """

                            # ==================== PHẦN FIELD INTELLIGENCE ====================
                            if use_field_intelligence and request_fields:
                                field_spec_str = "=== FIELD INTELLIGENCE (NGƯỜI DÙNG CUNG CẤP - BẮT BUỘC TUÂN THỦ) ===\n"
                                field_spec_str += "**TẤT CẢ TESTCASES PHẢI DỰA TRÊN THÔNG TIN NÀY, ĐÂY LÀ ĐIỀU KIỆN KIÊN QUYẾT:**\n\n"

                                # Phân loại fields để dễ nhìn
                                required_fields_list = []
                                enum_fields_list = []
                                range_fields_list = []
                                other_fields_list = []

                                for path, data in request_fields.items():
                                    field_info = f"• **{path}**:\n"
                                    field_info += f"  - Kiểu: {data.get('type', 'unknown')}\n"

                                    if data.get('required', False):
                                        field_info += f"  - **BẮT BUỘC: CÓ** (phải luôn tồn tại trong positive case)\n"
                                        required_fields_list.append(path)

                                    if data.get('enum'):
                                        enum_values = data['enum']
                                        field_info += f"  - Giá trị cho phép: {enum_values}\n"
                                        enum_fields_list.append(
                                            (path, enum_values))

                                    if data.get('min') is not None or data.get('max') is not None:
                                        min_val = data.get(
                                            'min', 'không giới hạn')
                                        max_val = data.get(
                                            'max', 'không giới hạn')
                                        field_info += f"  - Phạm vi: {min_val} đến {max_val}\n"
                                        range_fields_list.append(
                                            (path, min_val, max_val))

                                    if data.get('format'):
                                        field_info += f"  - Định dạng: {data['format']}\n"

                                    if data.get('example'):
                                        field_info += f"  - Ví dụ: {data['example']}\n"

                                    if data.get('description'):
                                        field_info += f"  - Mô tả: {data['description']}\n"

                                    if data.get('ai_hint'):
                                        field_info += f"  - Quy tắc validate: {data['ai_hint']}\n"

                                    other_fields_list.append(field_info + "\n")

                                # Hiển thị tổng hợp
                                if required_fields_list:
                                    field_spec_str += f"\n**FIELDS BẮT BUỘC ({len(required_fields_list)}):**\n"
                                    for field in required_fields_list:
                                        field_spec_str += f"- {field}\n"
                                    field_spec_str += "\n"

                                if enum_fields_list:
                                    field_spec_str += f"\n**FIELDS CÓ GIÁ TRỊ CỐ ĐỊNH ({len(enum_fields_list)}):**\n"
                                    for path, values in enum_fields_list:
                                        field_spec_str += f"- {path}: {values}\n"
                                    field_spec_str += "\n"

                                if range_fields_list:
                                    field_spec_str += f"\n**FIELDS CÓ GIỚI HẠN ({len(range_fields_list)}):**\n"
                                    for path, min_val, max_val in range_fields_list:
                                        field_spec_str += f"- {path}: từ {min_val} đến {max_val}\n"
                                    field_spec_str += "\n"

                                # Thêm tất cả chi tiết
                                field_spec_str += "\n**CHI TIẾT TỪNG FIELD:**\n"
                                for field_info in other_fields_list:
                                    field_spec_str += field_info

                                # ==================== QUAN TRỌNG: HƯỚNG DẪN CHO AI ====================
                                if ai_help_enabled:
                                    field_spec_str += """
        === HƯỚNG DẪN CHO AI KHI "TRỢ GIÚP AI" BẬT ===

        **NGUYÊN TẮC CỐT LÕI: Yêu cầu người dùng là ĐIỀU KIỆN KIÊN QUYẾT**

        1. **BẮT BUỘC PHẢI DÙNG** tất cả thông tin field intelligence ở trên
        2. **KHÔNG ĐƯỢC TỰ Ý** thay đổi, bỏ qua, hoặc thêm mới rules
        3. **AI CÓ THỂ ĐOÁN THÊM** nhưng PHẢI DỰA TRÊN rules đã có

        **CÁCH "TRỢ GIÚP AI" HOẠT ĐỘNG ĐÚNG:**
        - Dùng field intelligence của người dùng làm NỀN TẢNG BẮT BUỘC
        - Đề xuất THÊM testcase DỰA TRÊN rules đã có (ví dụ: kết hợp nhiều rules)
        - Đề xuất edge case DỰA TRÊN patterns thường gặp NHƯNG vẫn tuân thủ rules

        **VÍ DỤ CỤ THỂ:**
        Nếu field "productCode" có:
        - required: true
        - enum: ["P001", "P002", "P003"]

        AI PHẢI sinh:
        1. Positive case với productCode="P001" (đúng enum)
        2. Negative case missing productCode (vì required)
        3. Negative case với productCode="INVALID" (sai enum)
        4. **AI CÓ THỂ ĐỀ XUẤT THÊM:**
        - productCode="P002" (một enum khác)
        - productCode=null (nếu cho phép)
        - productCode="" (empty string)
        - SQL injection test CHO productCode field
        - XSS test CHO productCode field

        **LƯU Ý:** Tất cả đề xuất thêm PHẢI dựa trên field đã có và rules đã có.
        """
                                else:
                                    field_spec_str += """
        === HƯỚNG DẪN CHO AI KHI "TRỢ GIÚP AI" TẮT ===

        **CHẾ ĐỘ NGHIÊM NGẶT: CHỈ SINH testcase dựa trên thông tin field intelligence ở trên**

        - KHÔNG được đề xuất thêm bất cứ testcase nào không có trong mô tả
        - KHÔNG được đoán thêm fields, rules, hoặc validation
        - CHỈ dùng đúng các giá trị enum đã liệt kê
        - TUÂN THỦ chính xác tất cả rules
        """

                                # Thêm phần TESTCASE MẪU BẮT BUỘC
                                field_spec_str += "\n=== TESTCASES MẪU BẮT BUỘC (dựa trên field intelligence) ===\n"

                                # Positive case mẫu
                                field_spec_str += "\n**POSITIVE CASE MẪU (phải có):**\n"
                                field_spec_str += "- Tất cả required fields phải có giá trị hợp lệ\n"
                                field_spec_str += "- Tất cả enum fields phải dùng giá trị trong danh sách\n"
                                field_spec_str += "- Tất cả range fields phải trong khoảng cho phép\n"

                                # Negative cases mẫu cho từng loại field
                                if required_fields_list:
                                    field_spec_str += f"\n**NEGATIVE CASES CHO {len(required_fields_list)} REQUIRED FIELDS:**\n"
                                    # Hiển thị 3 cái đầu
                                    for field in required_fields_list[:3]:
                                        field_spec_str += f"- Missing {field}\n"

                                if enum_fields_list:
                                    field_spec_str += f"\n**NEGATIVE CASES CHO {len(enum_fields_list)} ENUM FIELDS:**\n"
                                    for field, values in enum_fields_list[:3]:
                                        field_spec_str += f"- {field} với giá trị không hợp lệ (không nằm trong {values})\n"
                                        field_spec_str += f"- {field} với giá trị rỗng/null\n"

                                if range_fields_list:
                                    field_spec_str += f"\n**NEGATIVE CASES CHO {len(range_fields_list)} RANGE FIELDS:**\n"
                                    for field, min_val, max_val in range_fields_list[:3]:
                                        if min_val != 'không giới hạn':
                                            field_spec_str += f"- {field} với giá trị nhỏ hơn {min_val}\n"
                                        if max_val != 'không giới hạn':
                                            field_spec_str += f"- {field} với giá trị lớn hơn {max_val}\n"

                                field_spec_str += "=== END FIELD INTELLIGENCE ===\n\n"

                                enhanced_prompt += field_spec_str

                                # Thêm vào session state để debug
                                # st.session_state.last_field_intelligence_prompt = field_spec_str

                                # st.success(
                                #     f"✅ AI sẽ TUÂN THỦ {len(request_fields)} fields của bạn làm ĐIỀU KIỆN KIÊN QUYẾT")
                            elif not use_field_intelligence:
                                # Không có Field Intelligence - AI phải đoán
                                enhanced_prompt += "\n=== NO FIELD INTELLIGENCE PROVIDED ===\n"
                                enhanced_prompt += "⚠️ **AI MUST GUESS request body structure based on:**\n"
                                enhanced_prompt += "1. Sample request body (if available)\n"
                                enhanced_prompt += "2. Sample response structure\n"
                                enhanced_prompt += "3. Common API patterns and your experience\n\n"

                                enhanced_prompt += "HƯỚNG DẪN CHO AI (GUESSING MODE):\n"
                                enhanced_prompt += "- Analyze the sample request/response to infer field structure\n"
                                enhanced_prompt += "- Guess possible fields in request body based on response\n"
                                enhanced_prompt += "- Propose testcases based on common API validations\n"
                                enhanced_prompt += "- Focus on required fields, data types, and format validations\n"
                                enhanced_prompt += "- **You MUST guess since no field information is provided**\n"
                                enhanced_prompt += "=== END NO FIELD INFO ===\n\n"

                                st.warning(
                                    "⚠️ Không có Field Intelligence - AI sẽ phải đoán request body")

                            # Thêm phần còn lại của prompt
                            enhanced_prompt += f"""
        Sinh đúng {batch_size} testcase với format JSON array, mỗi testcase có:
        - name: ngắn gọn, rõ ràng
        - description: chi tiết mục đích
        - type: Positive / Negative / Validation / Edge / Security
        - expected_status: mã HTTP chính xác
        - modified_request: chỉ ghi đè field thay đổi (body và headers)
        - expected_body: nếu có error message cụ thể (ví dụ "SURCHARGE_DUPLICATE_CODE")

        {"⚠️ LƯU Ý: CHỈ SINH testcase dựa trên mô tả ở trên, KHÔNG tự ý thêm testcase không có trong mô tả" if use_field_intelligence and not ai_help_enabled else "Hãy sinh case đa dạng, sáng tạo nhưng thực tế và tuân thủ field intelligence (nếu có)!"}
        """

                            with st.spinner(f"Đang gọi AI sinh batch {batch_idx + 1}..."):
                                # Gọi AI với đúng tham số
                                batch_testcases = generate_advanced_testcases_with_ai(
                                    request_info=request_info,
                                    response_info=response_info,
                                    api_key=api_key,
                                    model=model,
                                    extra_prompt=enhanced_prompt,
                                    field_intelligence=request_fields if use_field_intelligence and request_fields else None,
                                    strict_mode=(
                                        use_field_intelligence and not ai_help_enabled),
                                    user_requirements_are_mandatory=True,
                                    ai_help_enabled=ai_help_enabled
                                )

                                # FIX QUAN TRỌNG: Xử lý và thêm batch_testcases vào all_testcases
                                if batch_testcases:
                                    # FIX: Đảm bảo required fields có trong testcases
                                    if use_field_intelligence and request_fields:
                                        # Lấy body gốc từ request
                                        original_body = request_info.get(
                                            'body_parsed', {})
                                        if not isinstance(original_body, dict):
                                            original_body = {}

                                        # Fix testcases
                                        batch_testcases = fix_required_fields_in_testcases(
                                            batch_testcases,
                                            original_body,
                                            request_fields
                                        )

                                    # Đảm bảo mọi batch đều giữ nguyên headers gốc
                                    batch_testcases = ensure_headers_in_testcases(
                                        batch_testcases,
                                        st.session_state.editor.get(
                                            "headers", {})
                                    )

                                    # QUAN TRỌNG: Thêm batch_testcases vào danh sách chung
                                    if isinstance(batch_testcases, list) and batch_testcases:
                                        # <-- SỬA LỖI Ở ĐÂY
                                        all_testcases.extend(batch_testcases)
                                        st.success(
                                            f"✅ Batch {batch_idx + 1}: Sinh được {len(batch_testcases)} testcase (tổng: {len(all_testcases)})")

                                        # Debug info về strict mode
                                        if use_field_intelligence and not ai_help_enabled:
                                            st.info(
                                                f"🔒 Strict mode: Đã lọc {len(batch_testcases)} testcase chỉ dùng mô tả của bạn")
                                    else:
                                        st.warning(
                                            f"⚠️ Batch {batch_idx + 1}: Không sinh được testcase hợp lệ")
                                else:
                                    st.warning(
                                        f"⚠️ Batch {batch_idx + 1}: AI không trả về testcase nào")

                        # SAU KHI XONG TẤT CẢ BATCHES:
                        if all_testcases:
                            st.session_state.generated_testcases = all_testcases
                            st.success(
                                f"🎉 HOÀN TẤT! Tổng cộng sinh được **{len(all_testcases)} testcase** chất lượng cao, bao quát đầy đủ!")
                            st.balloons()

                            # So sánh với dự đoán
                            predicted_vs_actual = ""
                            if predicted_testcases > 0:
                                diff = len(all_testcases) - predicted_testcases
                                if diff > 5:
                                    predicted_vs_actual = f" (dự đoán: {predicted_testcases}, thực tế: {len(all_testcases)}, +{diff} cases)"
                                elif diff < -5:
                                    predicted_vs_actual = f" (dự đoán: {predicted_testcases}, thực tế: {len(all_testcases)}, {diff} cases)"

                            st.caption(
                                f"📊 Kết quả: {len(all_testcases)} testcases{predicted_vs_actual}")
                        else:
                            st.error(
                                "❌ Không sinh được testcase nào từ tất cả batch. Vui lòng thử lại với cấu hình khác.")

            with col_config:
                st.selectbox(
                    "Model AI đã chọn",
                    ["Gemini 2.5 Pro (Ổn định)", "Grok (xAI)", "Gemini 3 Pro Preview",
                        "Gemini 3 Flash Preview", "GPT-4o"],
                    key="ai_model_display",
                    disabled=True
                )
        st.markdown("---")

        # ──────────────────────────────────────────────────────
        # PHẦN DANH SÁCH TESTCASE - AN TOÀN 100% (sửa KeyError: None)
        # ──────────────────────────────────────────────────────

        st.subheader("📋 Danh sách Testcase")

        # Lấy testcases an toàn
        testcases_raw = st.session_state.get("generated_testcases")
        testcases = testcases_raw if isinstance(testcases_raw, list) else []

        # print("DEBUG - testcases type:", type(testcases))
        # print("DEBUG - số lượng testcases:", len(testcases)
        #   if testcases else "None hoặc rỗng")

        if not testcases:
            st.info("""
            **Chưa có testcase nào được tạo.**  
            Hãy thực hiện theo thứ tự:
            1. Paste lệnh cURL vào ô trên
            2. Nhấn **Send Request** để kiểm tra API
            3. Nhấn nút **✨ Tạo Testcases với AI** (nút xanh lớn)  
            Sau khi tạo xong, danh sách sẽ xuất hiện ở đây.
            """)
        else:
            tc_labels = []
            tc_map = {}

            for idx, tc in enumerate(testcases, start=1):
                original_name = tc.get('name', f"Testcase {idx}").strip()
                cleaned_name = original_name

                if '_' in original_name:
                    parts = original_name.split('_', 1)
                    if len(parts) > 1:
                        prefix = parts[0].lower()
                        if (prefix.startswith('tc') and prefix[2:].isdigit()) or \
                                (prefix.startswith('testcase') and prefix[8:].isdigit()):
                            cleaned_name = parts[1].strip()

                tc_name = f"TC{idx:02d}_{cleaned_name}"
                label = f"{tc_name} ({tc.get('type', 'Unknown')})"

                tc_labels.append(label)
                tc_map[label] = tc

            # Thêm tùy chọn mặc định để tránh None hoàn toàn
            options_list = ["-- Chọn một testcase --"] + tc_labels

            selected_label = st.selectbox(
                "👉 Chọn testcase để xem chi tiết",
                options=options_list,
                index=0  # Mặc định chọn dòng đầu tiên (hướng dẫn)
            )

            # print("DEBUG - selected_label:", selected_label)

            # Chỉ render khi đã chọn testcase thật (không phải dòng hướng dẫn)
            if selected_label and selected_label != "-- Chọn một testcase --" and selected_label in tc_map:
                selected_tc = tc_map[selected_label]

                st.divider()
                st.subheader(f"🧪 {selected_label}")

                col1, col2 = st.columns([1, 2])

                with col1:
                    st.markdown("### 📌 Thông tin")
                    st.write("**Type:**", selected_tc.get("type", "Unknown"))
                    st.write("**Expected Status:**",
                             selected_tc.get("expected_status", 200))
                    st.write("**Description:**",
                             selected_tc.get("description", "Không có mô tả"))

                with col2:
                    if selected_tc.get("modified_request"):
                        st.markdown("### 📤 Modified Request")
                        st.json(
                            selected_tc["modified_request"], expanded=False)

                    if selected_tc.get("expected_body"):
                        st.markdown("### 📥 Expected Body")
                        st.json(selected_tc["expected_body"], expanded=False)

            else:
                st.info(
                    "Vui lòng chọn một testcase cụ thể từ danh sách dropdown để xem chi tiết.")

                # Action buttons
                # col1, col2 = st.columns(2)
                # with col1:
            if st.button("Tạo Postman Collection", type="primary", use_container_width=True):
                with st.spinner("Đang tạo Postman Collection..."):
                    collection = generate_postman_collection(
                        testcases=st.session_state.generated_testcases,
                        base_method=st.session_state.editor["method"],
                        base_url=st.session_state.editor["url"],
                        base_headers=st.session_state.editor["headers"],
                        response_sample=st.session_state.curl_response_json,
                        request_body_sample=st.session_state.editor.get(
                            "body_raw", {}),
                        field_intelligence=st.session_state.get(
                            "field_intelligence_edited")
                    )
                    collection_json = json.dumps(
                        collection, indent=2, ensure_ascii=False)
                    st.session_state.last_collection_json = collection_json

                    # Xuất expected responses từ AI
                    expected_responses = {
                        "collection_name": collection["info"]["name"],
                        "run_time": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "items": []
                    }
                    for idx, tc in enumerate(st.session_state.generated_testcases, start=1):
                        item = {
                            "testcase_id": f"TC{idx:02d}",
                            "name": tc.get("name", f"Testcase {idx}"),
                            "description": tc.get("description", ""),
                            "type": tc.get("type", "Unknown"),
                            "expected_status": tc.get("expected_status", 200),
                            "expected_response_body": tc.get("expected_body")
                        }
                        expected_responses["items"].append(item)
                    expected_json = json.dumps(
                        expected_responses, indent=2, ensure_ascii=False)
                    expected_filename = f"expected_responses_{collection['info']['name']}.json"
                    # st.download_button(
                    #     label=f"⬇️ Tải Expected Responses JSON ({len(st.session_state.generated_testcases)} items)",
                    #     data=expected_json,
                    #     file_name=expected_filename,
                    #     mime="application/json",
                    #     use_container_width=True
                    # )

                    endpoint_name = urlparse(st.session_state.editor["url"]).path.strip(
                        "/").split("/")[-1] if st.session_state.editor.get("url") else "endpoint"
                    file_name = f"AI_Generated_{st.session_state.editor['method'].upper()}_{endpoint_name}_{len(st.session_state.generated_testcases)}_cases.json"

                    st.download_button(
                        label=f"⬇️ Tải Postman Collection ({len(st.session_state.generated_testcases)} requests)",
                        data=collection_json,
                        file_name=file_name,
                        mime="application/json",
                        use_container_width=True
                    )
                    st.success("Đã tạo thành công Postman Collection!")
                    st.balloons()

                # with col2:
                    # if st.button("Tải Testcase Excel Vip Pro", type="secondary", use_container_width=True):
                    #     with st.spinner("Đang tạo báo cáo testcase chuyên nghiệp..."):
                    #         wb = Workbook()
                    #         ws_cover = wb.active
                    #         ws_cover.title = "Cover"

                    #         # ─── SHEET COVER ────────────────────────────────────────
                    #         title_font = Font(name='Calibri', size=20,
                    #                           bold=True, color="1F4E78")
                    #         subtitle_font = Font(
                    #             name='Calibri', size=14, bold=True)
                    #         normal_font = Font(name='Calibri', size=11)

                    #         ws_cover['A2'] = "BÁO CÁO TESTCASE TỰ ĐỘNG"
                    #         ws_cover['A2'].font = title_font
                    #         ws_cover.merge_cells('A2:F2')
                    #         ws_cover['A2'].alignment = Alignment(
                    #             horizontal="center", vertical="center")

                    #         ws_cover['A4'] = "API Endpoint:"
                    #         ws_cover['B4'] = f"{st.session_state.editor['method']} {st.session_state.editor['url']}"
                    #         ws_cover['A4'].font = subtitle_font
                    #         ws_cover['B4'].font = normal_font

                    #         ws_cover['A5'] = "Ngày tạo:"
                    #         ws_cover['B5'] = datetime.now().strftime(
                    #             "%d/%m/%Y %H:%M")
                    #         ws_cover['A6'] = "Người tạo:"
                    #         ws_cover['B6'] = "Phạm Minh Đức"
                    #         ws_cover['A7'] = "Số lượng testcase:"
                    #         ws_cover['B7'] = len(
                    #             st.session_state.generated_testcases)

                    #         for row in range(4, 8):
                    #             ws_cover[f'A{row}'].font = subtitle_font
                    #             ws_cover[f'B{row}'].font = normal_font

                    #         ws_cover.column_dimensions['A'].use_container_width = 20
                    #         ws_cover.column_dimensions['B'].use_container_width = 60

                    #         # ─── SHEET SUMMARY ──────────────────────────────────────
                    #         ws_summary = wb.create_sheet("Summary", 1)

                    #         ws_summary['A1'] = "THỐNG KÊ TESTCASE"
                    #         ws_summary['A1'].font = Font(
                    #             bold=True, size=16, color="1F4E78")
                    #         ws_summary.merge_cells('A1:D1')
                    #         ws_summary['A1'].alignment = Alignment(
                    #             horizontal="center")

                    #         headers_summary = ["Loại Testcase",
                    #                            "Số lượng", "Tỷ lệ (%)", "Mô tả ngắn"]
                    #         for col, h in enumerate(headers_summary, 1):
                    #             cell = ws_summary.cell(3, col, h)
                    #             cell.font = Font(bold=True)
                    #             cell.fill = PatternFill(
                    #                 "solid", start_color="D9EAD3")
                    #             cell.alignment = Alignment(horizontal="center")

                    #         type_counts = {"Positive": 0, "Negative": 0,
                    #                        "Validation": 0, "Edge": 0, "Security": 0, "Other": 0}
                    #         for tc in st.session_state.generated_testcases:
                    #             t = tc.get("type", "Other")
                    #             type_counts[t] = type_counts.get(t, 0) + 1

                    #         total = len(st.session_state.generated_testcases)
                    #         row = 4
                    #         for t, cnt in type_counts.items():
                    #             if cnt == 0:
                    #                 continue
                    #             ws_summary[f'A{row}'] = t
                    #             ws_summary[f'B{row}'] = cnt
                    #             ws_summary[f'C{row}'] = f"{cnt / total * 100:.1f}%" if total > 0 else "0%"
                    #             ws_summary[f'D{row}'] = {
                    #                 "Positive": "Trường hợp thành công bình thường",
                    #                 "Negative": "Trường hợp lỗi dự kiến (4xx)",
                    #                 "Validation": "Kiểm tra validate input",
                    #                 "Edge": "Giá trị biên, max/min",
                    #                 "Security": "Kiểm tra bảo mật",
                    #                 "Other": "Các case khác"
                    #             }.get(t, "")
                    #             row += 1

                    #         # Format bảng Summary
                    #         tab = Table(displayName="SummaryTable",
                    #                     ref=f"A3:D{row-1}")
                    #         style = TableStyleInfo(name="TableStyleMedium9", showFirstColumn=False,
                    #                                showLastColumn=False, showRowStripes=True, showColumnStripes=False)
                    #         tab.tableStyleInfo = style
                    #         ws_summary.add_table(tab)

                    #         ws_summary.column_dimensions['A'].use_container_width = 18
                    #         ws_summary.column_dimensions['B'].use_container_width = 12
                    #         ws_summary.column_dimensions['C'].use_container_width = 12
                    #         ws_summary.column_dimensions['D'].use_container_width = 45

                    #         # ─── SHEET TESTCASES ────────────────────────────────────
                    #         ws_tc = wb.create_sheet("Testcases", 2)

                    #         headers = [
                    #             "STT", "ID TC", "Tên Testcase", "Loại", "Priority", "Mô tả",
                    #             "Method", "Endpoint", "Headers", "Body", "Expected Status", "Expected Body"
                    #         ]

                    #         # Header style
                    #         header_fill = PatternFill(
                    #             start_color="4F81BD", end_color="4F81BD", fill_type="solid")
                    #         header_font = Font(bold=True, color="FFFFFF")

                    #         for col_num, header in enumerate(headers, 1):
                    #             cell = ws_tc.cell(1, col_num, header)
                    #             cell.fill = header_fill
                    #             cell.font = header_font
                    #             cell.alignment = Alignment(
                    #                 horizontal="center", vertical="center", wrap_text=True)
                    #             cell.border = Border(left=Side(style='thin'), right=Side(style='thin'),
                    #                                  top=Side(style='thin'), bottom=Side(style='thin'))

                    #         # Dữ liệu
                    #         priority_map = {
                    #             "Positive": "Medium", "Negative": "High", "Validation": "High",
                    #             "Edge": "Medium", "Security": "Critical", "Other": "Low"
                    #         }

                    #         for i, tc in enumerate(st.session_state.generated_testcases):
                    #             mod_req = tc.get("modified_request") or {}
                    #             body = mod_req.get("body", {}) if isinstance(
                    #                 mod_req, dict) else {}
                    #             headers_mod = mod_req.get(
                    #                 "headers", {}) if isinstance(mod_req, dict) else {}

                    #             tc_type = tc.get("type", "Other")
                    #             priority = priority_map.get(tc_type, "Low")

                    #             row_data = [
                    #                 i + 1,
                    #                 f"AI-{i+1:03d}",
                    #                 tc.get("name", "N/A"),
                    #                 tc_type,
                    #                 priority,
                    #                 tc.get("description", ""),
                    #                 st.session_state.editor["method"],
                    #                 st.session_state.editor["url"],
                    #                 json.dumps(headers_mod, ensure_ascii=False,
                    #                            indent=2) if headers_mod else "-",
                    #                 json.dumps(body, ensure_ascii=False,
                    #                            indent=2) if body else "-",
                    #                 tc.get("expected_status", 200),
                    #                 json.dumps(tc.get("expected_body", {}),
                    #                            ensure_ascii=False, indent=2)
                    #             ]

                    #             for col_idx, value in enumerate(row_data, 1):
                    #                 cell = ws_tc.cell(i + 2, col_idx, value)
                    #                 cell.alignment = Alignment(
                    #                     wrap_text=True, vertical="top")
                    #                 cell.border = Border(left=Side(style='thin'), right=Side(style='thin'),
                    #                                      top=Side(style='thin'), bottom=Side(style='thin'))

                    #                 # Màu nền theo loại
                    #                 if tc_type == "Positive":
                    #                     cell.fill = PatternFill(
                    #                         start_color="E2F0D9", fill_type="solid")
                    #                 elif tc_type in ["Negative", "Validation"]:
                    #                     cell.fill = PatternFill(
                    #                         start_color="FCE4D6", fill_type="solid")
                    #                 elif tc_type == "Security":
                    #                     cell.fill = PatternFill(
                    #                         start_color="FFD966", fill_type="solid")

                    #                 # Màu Expected Status
                    #                 if col_idx == 11:
                    #                     if value == 200:
                    #                         cell.fill = PatternFill(
                    #                             "solid", start_color="C6EFCE")
                    #                     elif 400 <= value < 500:
                    #                         cell.fill = PatternFill(
                    #                             "solid", start_color="FFC7CE")
                    #                     else:
                    #                         cell.fill = PatternFill(
                    #                             "solid", start_color="FFD966")

                    #         # Tự động use_container_width + freeze
                    #         col_use_container_widths = [6, 10, 25, 12, 10,
                    #                       45, 8, 50, 30, 50, 12, 50]
                    #         for col, use_container_width in enumerate(col_use_container_widths, 1):
                    #             ws_tc.column_dimensions[get_column_letter(
                    #                 col)].use_container_width = use_container_width

                    #         ws_tc.freeze_panes = "A2"

                    #         # Thêm Table style cho dễ filter
                    #         tab_ref = f"A1:L{len(st.session_state.generated_testcases)+1}"
                    #         tab_tc = Table(
                    #             displayName="TestcasesTable", ref=tab_ref)
                    #         tab_tc.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showFirstColumn=False,
                    #                                                showLastColumn=False, showRowStripes=True, showColumnStripes=False)
                    #         ws_tc.add_table(tab_tc)

                    #         # ─── LƯU FILE ───────────────────────────────────────────
                    #         excel_buffer = io.BytesIO()
                    #         wb.save(excel_buffer)
                    #         excel_buffer.seek(0)

                    #         st.download_button(
                    #             label="⬇️ Tải Báo cáo Testcase Chuyên nghiệp (.xlsx)",
                    #             data=excel_buffer,
                    #             file_name=f"Testcase_Report_AI_{st.session_state.editor['method']}_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx",
                    #             mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    #             use_container_width=True
                    #         )

                    #     st.success(
                    #         "Đã tạo báo cáo chuyên nghiệp! File có trang bìa, summary, bảng filter, màu sắc phân loại rõ ràng.")
        st.markdown("---")
        # Container 6: Run Collection & Self-Heal
        # ==================== CONTAINER 6: RUN COLLECTION & SELF-HEAL ====================
        with st.container():
            st.markdown("### 6️⃣ Run & Self-Heal")

            run_cols = st.columns([2, 1, 1])

            with run_cols[0]:
                if st.button("▶️ Run Collection với Newman", type="primary", use_container_width=True):
                    if "last_collection_json" not in st.session_state or not st.session_state.last_collection_json:
                        st.error(
                            "❌ Chưa có collection để chạy!\nVui lòng bấm nút **Tạo Postman Collection** trước.")
                        st.stop()

                    collection_content = st.session_state.last_collection_json

                    with st.spinner("Đang chạy Newman (có thể mất vài giây)..."):
                        try:
                            # Tạo thư mục tạm riêng cho tab2
                            if "tab2_temp_dir" not in st.session_state:
                                st.session_state.tab2_temp_dir = tempfile.mkdtemp(
                                    prefix="newman_tab2_")

                            tmp_dir = st.session_state.tab2_temp_dir
                            collection_path = os.path.join(
                                tmp_dir, "collection.json")
                            json_report_path = os.path.join(
                                tmp_dir, "report.json")
                            html_report_path = os.path.join(
                                tmp_dir, "report.html")

                            with open(collection_path, "w", encoding="utf-8") as f:
                                f.write(collection_content)

                            npx_path = r"C:\Program Files\nodejs\npx.cmd"
                            cmd = [
                                npx_path,
                                "newman", "run", collection_path,
                                "--reporters", "cli,json,htmlextra",
                                "--reporter-json-export", json_report_path,
                                "--reporter-json-include-body",
                                "--reporter-json-include-request-body",
                                "--reporter-htmlextra-export", html_report_path,
                                "--reporter-htmlextra-logs",
                                "--reporter-htmlextra-show-request-body",
                                "--reporter-htmlextra-show-response-body",
                                "--suppress-exit-code",
                                "--timeout-request", "30000"
                            ]

                            result = sp.run(cmd, capture_output=True,
                                            text=True, timeout=600)

                            # if result.stdout:
                            #     with st.expander("📋 Newman CLI Output", expanded=False):
                            #         st.code(result.stdout, language="bash")

                            # if result.stderr:
                            #     with st.expander("⚠️ Newman Warnings/Errors", expanded=bool(result.stderr)):
                            #         st.code(result.stderr, language="bash")

                            # ─── LƯU ACTUAL RESPONSES JSON TỰ ĐỘNG ────────────────
                            actual_responses = []

                            if os.path.exists(json_report_path):
                                with open(json_report_path, "r", encoding="utf-8") as f:
                                    report = json.load(f)
                                st.session_state.newman_report = report
                                st.session_state.tab2_json_report_path = json_report_path

                                # Extract actual responses từ JSON report
                                if 'run' in report and 'executions' in report['run']:
                                    executions = report['run']['executions']

                                    for idx, execution in enumerate(executions):
                                        item = execution.get('item', {})
                                        request_info = execution.get(
                                            'request', {})
                                        response_info = execution.get(
                                            'response', {})

                                        # Lấy description/mô tả
                                        description_raw = item.get(
                                            'description', '')
                                        if isinstance(description_raw, dict):
                                            description = description_raw.get(
                                                'content', str(description_raw))
                                        elif isinstance(description_raw, str):
                                            description = description_raw
                                        else:
                                            description = str(
                                                description_raw) if description_raw else ""

                                        if not description or description.strip() == "":
                                            description = item.get(
                                                'name', f"Testcase {idx+1}")

                                        # Status từ JSON
                                        actual_status = response_info.get(
                                            'code', 0)

                                        # ==================== FIX: DECODE BASE64 BYTES ARRAY ====================
                                        # Response body từ JSON - FIX ĐÚNG CÁCH DECODE
                                        response_body = {}
                                        try:
                                            # Cách 1: Từ stream (raw response)
                                            if 'stream' in response_info and response_info['stream']:
                                                stream_data = response_info['stream']

                                                # Xử lý các trường hợp khác nhau của stream
                                                if isinstance(stream_data, dict):
                                                    # Trường hợp 1: Base64 encoded dạng bytes array
                                                    if 'data' in stream_data:
                                                        data_value = stream_data['data']

                                                        # Nếu là list of integers (ASCII codes)
                                                        if isinstance(data_value, list) and all(isinstance(x, int) for x in data_value):
                                                            try:
                                                                # Convert list of ints to bytes
                                                                bytes_data = bytes(
                                                                    data_value)
                                                                # Decode bytes to string
                                                                json_str = bytes_data.decode(
                                                                    'utf-8', errors='ignore')
                                                                # Parse JSON
                                                                response_body = json.loads(
                                                                    json_str)
                                                            except Exception as e:
                                                                # Fallback: thử decode như base64 string
                                                                try:
                                                                    # Convert list to string trước
                                                                    list_str = ''.join(
                                                                        chr(x) for x in data_value)
                                                                    # Parse JSON từ string
                                                                    response_body = json.loads(
                                                                        list_str)
                                                                except:
                                                                    response_body = {
                                                                        "error": f"Bytes array decode failed: {str(e)[:100]}", "raw_bytes": str(data_value)[:200]}

                                                        # Nếu là string (base64 encoded)
                                                        elif isinstance(data_value, str):
                                                            try:
                                                                import base64
                                                                # Decode base64 string
                                                                decoded = base64.b64decode(data_value).decode(
                                                                    'utf-8', errors='ignore')
                                                                response_body = json.loads(
                                                                    decoded)
                                                            except:
                                                                # Có thể đã là JSON string
                                                                try:
                                                                    response_body = json.loads(
                                                                        data_value)
                                                                except:
                                                                    response_body = {
                                                                        "raw_base64_string": data_value[:200]}

                                                    # Trường hợp 2: Dict với raw text
                                                    elif 'raw' in stream_data:
                                                        try:
                                                            raw_text = stream_data['raw']
                                                            if isinstance(raw_text, list):
                                                                # Convert list of ints to string
                                                                if all(isinstance(x, int) for x in raw_text):
                                                                    raw_text = ''.join(
                                                                        chr(x) for x in raw_text)
                                                                else:
                                                                    raw_text = ''.join(
                                                                        str(x) for x in raw_text)
                                                            response_body = json.loads(
                                                                raw_text)
                                                        except:
                                                            response_body = {
                                                                "raw_text": str(raw_text)[:500]}

                                                elif isinstance(stream_data, list):
                                                    # Trường hợp 3: List data - có thể là bytes array
                                                    try:
                                                        # Kiểm tra xem có phải là list of integers không
                                                        if all(isinstance(x, int) for x in stream_data):
                                                            # Convert bytes array to string
                                                            json_str = ''.join(
                                                                chr(x) for x in stream_data)
                                                            response_body = json.loads(
                                                                json_str)
                                                        else:
                                                            # Thử join các string
                                                            json_str = ''.join(
                                                                str(x) for x in stream_data)
                                                            response_body = json.loads(
                                                                json_str)
                                                    except json.JSONDecodeError:
                                                        # Thử parse từng phần tử
                                                        for item in stream_data:
                                                            if isinstance(item, str) and item.strip():
                                                                try:
                                                                    parsed = json.loads(
                                                                        item)
                                                                    if parsed:
                                                                        response_body = parsed
                                                                        break
                                                                except:
                                                                    continue
                                                    except Exception as e:
                                                        response_body = {
                                                            "error": f"List parse error: {str(e)[:100]}"}

                                                elif isinstance(stream_data, str):
                                                    # Trường hợp 4: String trực tiếp
                                                    try:
                                                        if stream_data.strip():
                                                            response_body = json.loads(
                                                                stream_data)
                                                        else:
                                                            response_body = {}
                                                    except json.JSONDecodeError:
                                                        # Có thể là plain text
                                                        response_body = {
                                                            "raw_response": stream_data[:500]}

                                                else:
                                                    # Trường hợp khác
                                                    response_body = {"unknown_format": str(
                                                        type(stream_data)), "raw_data": str(stream_data)[:200]}

                                            # Cách 2: Từ body field (nếu có) - SIMPLE FALLBACK
                                            elif 'body' in response_info and response_info['body']:
                                                body_data = response_info['body']

                                                # Đơn giản: nếu body là string, parse JSON
                                                if isinstance(body_data, str) and body_data.strip():
                                                    try:
                                                        response_body = json.loads(
                                                            body_data)
                                                    except:
                                                        response_body = {
                                                            "raw_body_text": body_data[:200]}

                                                # Nếu đã là dict, dùng luôn
                                                elif isinstance(body_data, dict):
                                                    response_body = body_data

                                                # List: thử parse
                                                elif isinstance(body_data, list):
                                                    try:
                                                        # Nếu là list of ints (bytes array)
                                                        if all(isinstance(x, int) for x in body_data):
                                                            json_str = ''.join(
                                                                chr(x) for x in body_data)
                                                            response_body = json.loads(
                                                                json_str)
                                                        else:
                                                            response_body = {
                                                                "list_body": body_data}
                                                    except:
                                                        response_body = {
                                                            "raw_list": str(body_data)[:200]}

                                            # Cách 3: Đơn giản hóa - chỉ parse từ text field
                                            elif 'text' in response_info and response_info['text']:
                                                text_data = response_info['text']
                                                if isinstance(text_data, str) and text_data.strip():
                                                    try:
                                                        response_body = json.loads(
                                                            text_data)
                                                    except:
                                                        response_body = {
                                                            "raw_text": text_data[:200]}
                                                elif isinstance(text_data, dict):
                                                    response_body = text_data

                                            # Cách 4: TRY SIMPLE APPROACH - ĐƠN GIẢN NHẤT
                                            # Thử tìm JSON trong mọi field của response_info
                                            if (not response_body or response_body == {}) and isinstance(response_info, dict):
                                                # Tìm field nào chứa JSON string
                                                for key, value in response_info.items():
                                                    if isinstance(value, str) and value.strip():
                                                        # Kiểm tra xem có phải JSON không
                                                        value_clean = value.strip()
                                                        if (value_clean.startswith('{') and value_clean.endswith('}')) or \
                                                                (value_clean.startswith('[') and value_clean.endswith(']')):
                                                            try:
                                                                response_body = json.loads(
                                                                    value_clean)
                                                                break  # Dùng cái đầu tiên tìm thấy
                                                            except:
                                                                continue

                                                # Nếu không tìm thấy, thử tìm list of ints
                                                if not response_body:
                                                    for key, value in response_info.items():
                                                        if isinstance(value, list) and len(value) > 0:
                                                            # Kiểm tra xem có phải bytes array không
                                                            if all(isinstance(x, int) and 0 <= x <= 255 for x in value[:10]):
                                                                try:
                                                                    json_str = ''.join(
                                                                        chr(x) for x in value)
                                                                    if json_str.strip().startswith('{'):
                                                                        response_body = json.loads(
                                                                            json_str)
                                                                        break
                                                                except:
                                                                    continue

                                            # Nếu vẫn empty, tạo placeholder
                                            if not response_body or response_body == {}:
                                                response_body = {
                                                    "status": actual_status,
                                                    "message": "Response body not captured or empty",
                                                    "response_info_keys": list(response_info.keys()) if isinstance(response_info, dict) else []
                                                }

                                        except json.JSONDecodeError as je:
                                            # Lưu error và raw data để debug
                                            response_body = {
                                                "json_decode_error": str(je),
                                                "response_info": str(response_info)[:500] if response_info else "No response info",
                                                "suggestion": "Check if response is valid JSON or bytes array"
                                            }

                                        except Exception as e:
                                            response_body = {
                                                "parse_error": f"{type(e).__name__}: {str(e)[:100]}",
                                                "response_type": type(response_info).__name__ if response_info else "None"
                                            }

                                        # Đảm bảo response_body là dict
                                        if not isinstance(response_body, dict):
                                            try:
                                                if isinstance(response_body, (str, int, float, bool, type(None))):
                                                    response_body = {
                                                        "value": response_body}
                                                else:
                                                    response_body = {
                                                        "parsed": str(response_body)[:200]}
                                            except:
                                                response_body = {
                                                    "unknown_response": "Cannot process response"}

                                        # Request body từ JSON - FIX: Parse đúng cách
                                        request_body = {}
                                        try:
                                            if 'body' in request_info:
                                                if isinstance(request_info['body'], dict):
                                                    if 'raw' in request_info['body']:
                                                        request_body = json.loads(
                                                            request_info['body']['raw'])
                                                    elif 'mode' in request_info['body'] and request_info['body']['mode'] == 'raw':
                                                        request_body = json.loads(
                                                            request_info['body'].get('raw', '{}'))
                                                    else:
                                                        request_body = request_info['body']
                                                elif isinstance(request_info['body'], str):
                                                    request_body = json.loads(
                                                        request_info['body'])
                                        except:
                                            try:
                                                # Fallback: lấy từ raw text
                                                request_body_raw = ""
                                                if isinstance(request_info.get('body'), dict):
                                                    request_body_raw = request_info['body'].get(
                                                        'raw', '{}')
                                                elif isinstance(request_info.get('body'), str):
                                                    request_body_raw = request_info['body']

                                                # Clean và parse
                                                if request_body_raw:
                                                    # Loại bỏ \n và extra spaces
                                                    cleaned = request_body_raw.replace(
                                                        '\n', '').strip()
                                                    if cleaned.startswith('{') and cleaned.endswith('}'):
                                                        request_body = json.loads(
                                                            cleaned)
                                            except:
                                                request_body = {"raw_request": str(
                                                    request_info.get('body', {}))}

                                        # Headers từ JSON - FIX: Parse đúng cách
                                        request_headers = {}
                                        if 'headers' in request_info:
                                            headers_list = request_info['headers']
                                            if isinstance(headers_list, list):
                                                for header in headers_list:
                                                    if isinstance(header, dict) and 'key' in header and 'value' in header:
                                                        request_headers[header['key']
                                                                        ] = header['value']
                                            elif isinstance(headers_list, dict):
                                                request_headers = headers_list

                                        # Response time và size
                                        response_time = response_info.get(
                                            'responseTime', 0)
                                        response_size = response_info.get('responseSize', 0) or len(
                                            str(response_info.get('stream', '')))

                                        actual_responses.append({
                                            "index": idx,
                                            "testcase_id": f"TC{idx+1:03d}",
                                            "name": item.get('name', f"Testcase {idx+1}"),
                                            "description": description,
                                            "actual_status": actual_status,
                                            "request_headers": request_headers,
                                            "request_body": request_body,
                                            "response_body": response_body,
                                            "response_time": response_time,
                                            "response_size": response_size,
                                            "mo_ta": description  # Thêm trường này cho Excel
                                        })

                                # DEBUG: Hiển thị thông tin chi tiết về responses
                                # with st.expander("🔍 Debug Response Data", expanded=False):
                                #     st.write(
                                #         f"Total testcases: {len(actual_responses)}")

                                #     # Hiển thị sample response
                                #     if actual_responses:
                                #         sample = actual_responses[0]
                                #         st.write("**Sample response data:**")
                                #         st.json({
                                #             "index": sample["index"],
                                #             "name": sample["name"],
                                #             "actual_status": sample["actual_status"],
                                #             "response_body_type": type(sample["response_body"]),
                                #             "response_body_keys": list(sample["response_body"].keys()) if isinstance(sample["response_body"], dict) else "Not dict",
                                #             "response_size": sample["response_size"]
                                #         })

                                #         # Hiển thị full response nếu có
                                #         if sample["response_body"]:
                                #             st.write("**Full response body:**")
                                #             st.json(sample["response_body"])
                                #         else:
                                #             st.warning(
                                #                 "Response body is empty!")

                                #         # Hiển thị request info
                                #         st.write("**Request info:**")
                                #         st.json({
                                #             "request_body": sample["request_body"],
                                #             "request_headers_count": len(sample["request_headers"])
                                #         })

                            # Lưu actual responses vào file
                            if actual_responses:
                                actual_responses_data = {
                                    "collection_name": f"AI_Generated_{st.session_state.editor['method'].upper()}_{urlparse(st.session_state.editor['url']).path.strip('/').split('/')[-1]}",
                                    "run_timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                    "total_testcases": len(actual_responses),
                                    "success_count": sum(1 for r in actual_responses if 200 <= r['actual_status'] < 300),
                                    "failure_count": sum(1 for r in actual_responses if r['actual_status'] >= 400),
                                    "testcases": actual_responses
                                }

                                # Lưu vào thư mục Downloads của user
                                downloads_dir = os.path.join(
                                    os.path.expanduser("~"), "Downloads")
                                actual_file_name = f"actual_responses_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
                                actual_file_path = os.path.join(
                                    downloads_dir, actual_file_name)

                                with open(actual_file_path, "w", encoding="utf-8") as f:
                                    json.dump(actual_responses_data,
                                              f, indent=2, ensure_ascii=False)

                                st.session_state.tab2_actual_responses = actual_responses_data
                                st.session_state.tab2_actual_file_path = actual_file_path

                                st.success(
                                    f"✅ Đã lưu actual responses vào file: **{actual_file_path}**")

                                # Hiển thị thống kê
                                col1, col2, col3 = st.columns(3)
                                with col1:
                                    st.metric("Total", len(actual_responses))
                                with col2:
                                    st.metric("Success", sum(
                                        1 for r in actual_responses if 200 <= r['actual_status'] < 300))
                                with col3:
                                    st.metric("Failed", sum(
                                        1 for r in actual_responses if r['actual_status'] >= 400))

                                # Hiển thị preview responses
                                # with st.expander("📋 Preview Actual Responses", expanded=True):
                                #     preview_data = []
                                #     # Hiển thị 10 cái đầu
                                #     for i, resp in enumerate(actual_responses[:10]):
                                #         preview_data.append({
                                #             "TC": resp["testcase_id"],
                                #             "Name": resp["name"][:30] + "..." if len(resp["name"]) > 30 else resp["name"],
                                #             "Status": resp["actual_status"],
                                #             "Response Body": "✅" if resp["response_body"] and resp["response_body"] != {} else "❌",
                                #             "Size": f"{resp['response_size']} bytes"
                                #         })

                                #     if preview_data:
                                #         df_preview = pd.DataFrame(preview_data)
                                #         st.dataframe(df_preview)

                                # Tạo nút download ngay lập tức
                                with open(actual_file_path, "r", encoding="utf-8") as f:
                                    actual_json_content = f.read()

                                # st.download_button(
                                #     label="⬇️ Tải Actual Responses JSON",
                                #     data=actual_json_content,
                                #     file_name=actual_file_name,
                                #     mime="application/json",
                                #     use_container_width=True
                                # )

                                # ==================== THÊM PHẦN TẠO EXCEL TẠI ĐÂY ====================
                                with st.spinner("Tạo file Excel báo cáo chuyên nghiệp..."):
                                    try:
                                        # Sử dụng actual_responses làm request_details
                                        request_details = actual_responses

                                        # ==================== LẤY HEADERS TỪ HEALED COLLECTION ====================
                                        headers_from_healed_collection = {}

                                        if "last_fixed_collection_json" in st.session_state:
                                            try:
                                                healed_collection = json.loads(
                                                    st.session_state.last_fixed_collection_json)

                                                if "item" in healed_collection:
                                                    for item in healed_collection["item"]:
                                                        if "request" in item and "header" in item["request"]:
                                                            request_name = item.get(
                                                                "name", "")
                                                            # Debug: Hiển thị tên request đang xử lý
                                                            print(
                                                                f"DEBUG: Processing request: {request_name}")

                                                            headers_list = item["request"]["header"]
                                                            headers_dict = {}

                                                            for h in headers_list:
                                                                if isinstance(h, dict):
                                                                    key = h.get(
                                                                        "key", "")
                                                                    value = h.get(
                                                                        "value", "")
                                                                    if key:
                                                                        headers_dict[key] = value

                                                            # Lưu cả tên đầy đủ và tên làm sạch
                                                            headers_from_healed_collection[request_name] = headers_dict

                                                            # Debug
                                                            if headers_dict:
                                                                print(
                                                                    f"DEBUG: Added {len(headers_dict)} headers for '{request_name}'")
                                                                print(
                                                                    f"DEBUG: Headers: {list(headers_dict.keys())}")

                                                print(
                                                    f"DEBUG: Total headers mapped from healed collection: {len(headers_from_healed_collection)}")

                                            except Exception as e:
                                                print(
                                                    f"ERROR parsing healed collection: {e}")
                                                import traceback
                                                print(traceback.format_exc())

                                        # ==================== TẠO WORKBOOK ====================
                                        wb = Workbook()

                                        # ==================== SHEET COVER ====================
                                        ws_cover = wb.active
                                        ws_cover.title = "Cover"

                                        # Title
                                        title_font = Font(
                                            name='Calibri', size=22, bold=True, color="1F4E78")
                                        subtitle_font = Font(
                                            name='Calibri', size=14, bold=True, color="2F5496")
                                        normal_font = Font(
                                            name='Calibri', size=11)
                                        highlight_font = Font(
                                            name='Calibri', size=11, bold=True, color="1F4E78")

                                        ws_cover['A2'] = "BÁO CÁO KIỂM THỬ API"
                                        ws_cover['A2'].font = title_font
                                        ws_cover.merge_cells('A2:F2')
                                        ws_cover['A2'].alignment = Alignment(
                                            horizontal="center", vertical="center")

                                        ws_cover['A4'] = "THÔNG TIN DỰ ÁN"
                                        ws_cover['A4'].font = subtitle_font
                                        ws_cover.merge_cells('A4:B4')

                                        project_info = [
                                            ("Collection:",
                                             "AI Generated Collection"),
                                            ("Endpoint:",
                                                f"{st.session_state.editor['method']} {st.session_state.editor['url']}"),
                                            ("Ngày chạy:", datetime.now().strftime(
                                                "%d/%m/%Y %H:%M:%S")),
                                            ("Số testcase:", len(request_details)),
                                            ("Người thực hiện:", "Phạm Minh Đức"),
                                            ("Phiên bản:", "1.0")
                                        ]

                                        for i, (label, value) in enumerate(project_info, start=5):
                                            ws_cover[f'A{i}'] = label
                                            ws_cover[f'A{i}'].font = highlight_font
                                            ws_cover[f'B{i}'] = value
                                            ws_cover[f'B{i}'].font = normal_font

                                        # Thêm border cho project info
                                        for row in range(4, 4 + len(project_info) + 1):
                                            for col in [1, 2]:
                                                cell = ws_cover.cell(
                                                    row=row, column=col)
                                                cell.border = Border(
                                                    left=Side(style='thin'),
                                                    right=Side(style='thin'),
                                                    top=Side(style='thin'),
                                                    bottom=Side(style='thin')
                                                )

                                        # Thông tin thống kê
                                        ws_cover['A12'] = "THỐNG KÊ KẾT QUẢ"
                                        ws_cover['A12'].font = subtitle_font
                                        ws_cover.merge_cells('A12:B12')

                                        # Tính thống kê
                                        total_cases = len(request_details)
                                        success_cases = sum(
                                            1 for req in request_details if 200 <= req.get('actual_status', 0) < 300)
                                        fail_cases = total_cases - success_cases
                                        success_rate = (
                                            success_cases / total_cases * 100) if total_cases > 0 else 0

                                        stats_info = [
                                            ("Tổng số testcase:", total_cases),
                                            ("Pass (2xx):", success_cases),
                                            ("Fail (4xx/5xx):", fail_cases),
                                            ("Tỷ lệ thành công:",
                                                f"{success_rate:.1f}%")
                                        ]

                                        for i, (label, value) in enumerate(stats_info, start=13):
                                            ws_cover[f'A{i}'] = label
                                            ws_cover[f'A{i}'].font = highlight_font
                                            ws_cover[f'B{i}'] = value
                                            ws_cover[f'B{i}'].font = normal_font

                                            # Tô màu cho kết quả
                                            cell = ws_cover[f'B{i}']
                                            if "Pass" in label:
                                                cell.fill = PatternFill(
                                                    "solid", start_color="C6EFCE")
                                            elif "Fail" in label:
                                                cell.fill = PatternFill(
                                                    "solid", start_color="FFC7CE")
                                            elif "Tỷ lệ" in label:
                                                if success_rate >= 90:
                                                    cell.fill = PatternFill(
                                                        "solid", start_color="C6EFCE")
                                                elif success_rate >= 70:
                                                    cell.fill = PatternFill(
                                                        "solid", start_color="FFEB9C")
                                                else:
                                                    cell.fill = PatternFill(
                                                        "solid", start_color="FFC7CE")

                                        # Thêm border cho stats
                                        for row in range(12, 12 + len(stats_info) + 1):
                                            for col in [1, 2]:
                                                cell = ws_cover.cell(
                                                    row=row, column=col)
                                                cell.border = Border(
                                                    left=Side(style='thin'),
                                                    right=Side(style='thin'),
                                                    top=Side(style='thin'),
                                                    bottom=Side(style='thin')
                                                )

                                        # Điều chỉnh độ rộng cột
                                        ws_cover.column_dimensions['A'].width = 25
                                        ws_cover.column_dimensions['B'].width = 40

                                        # ==================== SHEET TESTCASE DETAILS ====================
                                        ws_detail = wb.create_sheet(
                                            "Chi tiết Testcases", 0)

                                        # Headers với cột Pass/Fail
                                        headers = [
                                            "STT", "Mô tả Testcase", "Status thực tế",
                                            "Kết quả", "Tester Review",
                                            "Headers", "Request Body", "Response"
                                        ]

                                        # Header style
                                        header_fill = PatternFill(
                                            "solid", start_color="4472C4")
                                        header_font = Font(
                                            bold=True, color="FFFFFF", name="Calibri", size=11)
                                        header_alignment = Alignment(
                                            horizontal="center", vertical="center", wrap_text=True)

                                        for col_num, header in enumerate(headers, 1):
                                            cell = ws_detail.cell(
                                                1, col_num, header)
                                            cell.fill = header_fill
                                            cell.font = header_font
                                            cell.alignment = header_alignment
                                            cell.border = Border(
                                                left=Side(
                                                    style='medium', color="1F4E78"),
                                                right=Side(
                                                    style='medium', color="1F4E78"),
                                                top=Side(
                                                    style='medium', color="1F4E78"),
                                                bottom=Side(
                                                    style='medium', color="1F4E78")
                                            )

                                        # Tạo DataValidation cho cột Tester Review
                                        dv = DataValidation(
                                            type="list", formula1='"PASS,FAIL,BLOCKED,NOT TESTED"', allow_blank=True)
                                        dv.error = 'Chọn giá trị từ danh sách'
                                        dv.errorTitle = 'Lỗi nhập liệu'
                                        dv.prompt = 'Chọn PASS, FAIL, BLOCKED hoặc NOT TESTED'
                                        dv.promptTitle = 'Review kết quả'
                                        ws_detail.add_data_validation(dv)

                                        # Điền dữ liệu với border đẹp
                                        for i, req in enumerate(request_details):
                                            actual_status = req.get(
                                                "actual_status", 0)

                                            # Xác định kết quả tự động dựa trên status
                                            if 200 <= actual_status < 300:
                                                auto_result = "✅ PASS"
                                                result_color = "C6EFCE"
                                            elif 400 <= actual_status < 600:
                                                auto_result = "❌ FAIL"
                                                result_color = "FFC7CE"
                                            else:
                                                auto_result = "⚠️ UNKNOWN"
                                                result_color = "FFEB9C"

                                            # ==================== LẤY HEADERS CHO EXCEL - RECREATE SELF-HEAL LOGIC ====================
                                            tc_name = req.get(
                                                "name", f"Testcase {i+1}")
                                            headers_dict = {}
                                            headers_source = "Unknown"

                                            try:
                                                # DEBUG: In thông tin để trace
                                                print(
                                                    f"DEBUG Excel: Processing testcase {i+1}: '{tc_name}'")

                                                # ==================== CÁCH 1: TỪ AI-GENERATED TESTCASES (GIỐNG SELF-HEAL) ====================
                                                original_testcases = st.session_state.get(
                                                    "generated_testcases", [])

                                                if i < len(original_testcases):
                                                    original_tc = original_testcases[i]
                                                    print(
                                                        f"DEBUG: Found original TC at index {i}")

                                                    # 1. Xác định source request - GIỐNG Self-Heal
                                                    original_request = {}
                                                    if "request" in original_tc:
                                                        original_request = original_tc["request"]
                                                        print(
                                                            f"DEBUG: Using 'request' field")
                                                    elif "modified_request" in original_tc:
                                                        original_request = original_tc["modified_request"]
                                                        print(
                                                            f"DEBUG: Using 'modified_request' field")
                                                    else:
                                                        print(
                                                            f"DEBUG: No request field found in original TC")

                                                    # 2. Extract headers - GIỐNG Self-Heal
                                                    if original_request:
                                                        # ƯU TIÊN 1: 'header' field (Postman format)
                                                        if "header" in original_request:
                                                            headers_data = original_request["header"]
                                                            print(
                                                                f"DEBUG: Found 'header' field, type: {type(headers_data)}")

                                                            if isinstance(headers_data, list):
                                                                for h in headers_data:
                                                                    if isinstance(h, dict):
                                                                        key = h.get(
                                                                            "key", "").strip()
                                                                        value = str(
                                                                            h.get("value", "")).strip()
                                                                        if key:  # Chỉ thêm nếu có key
                                                                            headers_dict[key] = value
                                                                print(
                                                                    f"DEBUG: Extracted {len(headers_dict)} headers from 'header' list")

                                                        # ƯU TIÊN 2: 'headers' field (camelCase)
                                                        elif "headers" in original_request:
                                                            headers_data = original_request["headers"]
                                                            print(
                                                                f"DEBUG: Found 'headers' field, type: {type(headers_data)}")

                                                            if isinstance(headers_data, dict):
                                                                headers_dict = {
                                                                    k: str(v).strip() for k, v in headers_data.items() if k}
                                                            elif isinstance(headers_data, list):
                                                                for h in headers_data:
                                                                    if isinstance(h, dict) and "key" in h:
                                                                        key = h["key"].strip(
                                                                        )
                                                                        value = str(
                                                                            h.get("value", "")).strip()
                                                                        if key:
                                                                            headers_dict[key] = value
                                                            print(
                                                                f"DEBUG: Extracted {len(headers_dict)} headers from 'headers' field")

                                                    # 3. Fallback: Nếu không có headers từ AI collection, dùng từ editor
                                                    if not headers_dict:
                                                        print(
                                                            f"DEBUG: No headers from AI collection, using editor headers")
                                                        editor_headers = st.session_state.editor.get(
                                                            "headers", {})
                                                        headers_dict = {
                                                            k: str(v).strip() for k, v in editor_headers.items() if k}
                                                        headers_source = "Editor Headers"

                                                    else:
                                                        headers_source = f"AI Collection (exact copy)"

                                                    # 4. ĐẢM BẢO Content-Type (nếu có body) - GIỐNG Self-Heal
                                                    body_type = st.session_state.editor.get(
                                                        "body_type", "none")
                                                    if body_type != "none":
                                                        # Kiểm tra xem đã có Content-Type chưa (không phân biệt hoa thường)
                                                        has_content_type = any(
                                                            key.lower() == "content-type" for key in headers_dict.keys())

                                                        if not has_content_type:
                                                            content_type_map = {
                                                                "form-data": "multipart/form-data",
                                                                "x-www-form-urlencoded": "application/x-www-form-urlencoded",
                                                                "raw": "application/json"
                                                            }
                                                            content_type = content_type_map.get(
                                                                body_type, "application/json")
                                                            headers_dict["Content-Type"] = content_type
                                                            print(
                                                                f"DEBUG: Added Content-Type: {content_type}")

                                                    print(
                                                        f"DEBUG: Final headers count: {len(headers_dict)}")

                                                else:
                                                    print(
                                                        f"DEBUG: No original TC at index {i}")

                                                    # ==================== CÁCH 2: TỪ EDITOR (fallback 1) ====================
                                                    editor_headers = st.session_state.editor.get(
                                                        "headers", {})
                                                    if editor_headers:
                                                        headers_dict = {
                                                            k: str(v).strip() for k, v in editor_headers.items() if k}
                                                        headers_source = "Editor Headers (no original TC)"
                                                        print(
                                                            f"DEBUG: Using editor headers: {len(headers_dict)} items")

                                                    # ==================== CÁCH 3: TỪ ACTUAL RESPONSE (fallback 2) ====================
                                                    else:
                                                        headers_dict = req.get(
                                                            "request_headers", {})
                                                        if headers_dict:
                                                            headers_source = "Actual Response Headers"
                                                            print(
                                                                f"DEBUG: Using actual response headers: {len(headers_dict)} items")
                                                        else:
                                                            headers_source = "No Headers Found"
                                                            print(
                                                                f"DEBUG: No headers found from any source")

                                            except Exception as e:
                                                print(
                                                    f"ERROR extracting headers for testcase {i+1}: {str(e)}")
                                                import traceback
                                                print(traceback.format_exc())

                                                # Fallback cứu hộ
                                                headers_dict = req.get(
                                                    "request_headers", {}) or {}
                                                headers_source = f"Error Fallback: {str(e)[:50]}"

                                            # Format cho Excel
                                            if headers_dict:
                                                headers_str = json.dumps(
                                                    headers_dict, ensure_ascii=False, indent=2)
                                                headers_count = len(
                                                    headers_dict)
                                            else:
                                                headers_str = "{}"
                                                headers_count = 0

                                            # Thêm comment về nguồn headers
                                            headers_comment = f"Source: {headers_source}, Count: {headers_count}"
                                            print(
                                                f"DEBUG Excel Headers for '{tc_name}': {headers_comment}")

                                            # Chuyển đổi các dictionary thành JSON string
                                            request_body = req.get(
                                                "request_body", {})
                                            response_body = req.get(
                                                "response_body", {})

                                            # Chuyển dictionary sang JSON string
                                            request_body_str = json.dumps(
                                                request_body, ensure_ascii=False, indent=2) if request_body else "{}"
                                            response_body_str = json.dumps(
                                                response_body, ensure_ascii=False, indent=2) if response_body else "{}"

                                            row_data = [
                                                i + 1,
                                                req.get(
                                                    "mo_ta", f"Testcase {i+1}"),
                                                actual_status if actual_status != 0 else "N/A",
                                                auto_result,
                                                "",
                                                headers_str,
                                                request_body_str,
                                                response_body_str
                                            ]

                                            for col_idx, value in enumerate(row_data, 1):
                                                cell = ws_detail.cell(
                                                    i + 2, col_idx, value)
                                                cell.alignment = Alignment(
                                                    wrap_text=True, vertical="top")

                                                # Áp dụng border cho tất cả ô
                                                cell.border = Border(
                                                    left=Side(
                                                        style='thin', color="D9D9D9"),
                                                    right=Side(
                                                        style='thin', color="D9D9D9"),
                                                    top=Side(
                                                        style='thin', color="D9D9D9"),
                                                    bottom=Side(
                                                        style='thin', color="D9D9D9")
                                                )

                                                # Tô màu cột status
                                                if col_idx == 3:
                                                    if 200 <= actual_status < 300:
                                                        cell.fill = PatternFill(
                                                            "solid", start_color="C6EFCE")
                                                    elif 400 <= actual_status < 500:
                                                        cell.fill = PatternFill(
                                                            "solid", start_color="FFC7CE")
                                                    elif 500 <= actual_status < 600:
                                                        cell.fill = PatternFill(
                                                            "solid", start_color="F8CBAD")
                                                    else:
                                                        cell.fill = PatternFill(
                                                            "solid", start_color="FFEB9C")

                                                # Tô màu cột kết quả tự động
                                                elif col_idx == 4:
                                                    cell.fill = PatternFill(
                                                        "solid", start_color=result_color)
                                                    cell.font = Font(bold=True)

                                                # Tô màu xen kẽ cho các dòng
                                                elif col_idx == 1 and i % 2 == 1:
                                                    cell.fill = PatternFill(
                                                        "solid", start_color="F2F2F2")

                                                # Định dạng cho cột headers (cột 6)
                                                elif col_idx == 6:
                                                    if headers_count > 0:
                                                        cell.fill = PatternFill(
                                                            "solid", start_color="E2F0D9")  # Màu xanh nhạt
                                                        # Thêm comment về số lượng headers
                                                        from openpyxl.comments import Comment
                                                        cell.comment = Comment(
                                                            f"Source: {headers_source}\nTotal headers: {headers_count}\nIncludes: {', '.join(list(headers_dict.keys())[:5]) if headers_dict else 'None'}",
                                                            "System")
                                                    else:
                                                        cell.fill = PatternFill(
                                                            # Màu đỏ nhạt (lỗi)
                                                            "solid", start_color="FFC7CE")
                                                        cell.comment = Comment(
                                                            "WARNING: No headers found in self-healed collection",
                                                            "System")

                                                # Định dạng cho cột tester review
                                                elif col_idx == 5:
                                                    cell.fill = PatternFill(
                                                        "solid", start_color="E2EFDA")
                                                    # Áp dụng data validation
                                                    dv.add(cell)

                                        # Điều chỉnh độ rộng cột
                                        col_widths = [
                                            8, 60, 15, 15, 20, 40, 60, 60]
                                        for col, width in enumerate(col_widths, 1):
                                            ws_detail.column_dimensions[get_column_letter(
                                                col)].width = width

                                        ws_detail.freeze_panes = "A2"

                                        # Thêm AutoFilter
                                        max_row = len(request_details) + 1
                                        tab_ref = f"A1:{get_column_letter(len(headers))}{max_row}"
                                        tab_detail = Table(
                                            displayName="TestcaseDetails", ref=tab_ref)
                                        tab_detail.tableStyleInfo = TableStyleInfo(
                                            name="TableStyleMedium9",
                                            showFirstColumn=False,
                                            showLastColumn=False,
                                            showRowStripes=True,
                                            showColumnStripes=True
                                        )
                                        ws_detail.add_table(tab_detail)

                                        # ==================== SHEET SUMMARY ====================
                                        ws_summary = wb.create_sheet(
                                            "Tổng kết", 1)

                                        # Title
                                        ws_summary['A1'] = "TỔNG KẾT KẾT QUẢ KIỂM THỬ"
                                        ws_summary['A1'].font = Font(
                                            name='Calibri', size=16, bold=True, color="1F4E78")
                                        ws_summary.merge_cells('A1:D1')
                                        ws_summary['A1'].alignment = Alignment(
                                            horizontal="center")

                                        # Headers
                                        summary_headers = [
                                            "Loại kết quả", "Số lượng", "Tỷ lệ", "Ghi chú"]
                                        for col_num, header in enumerate(summary_headers, 1):
                                            cell = ws_summary.cell(
                                                3, col_num, header)
                                            cell.font = Font(
                                                bold=True, color="FFFFFF")
                                            cell.fill = PatternFill(
                                                "solid", start_color="4472C4")
                                            cell.alignment = Alignment(
                                                horizontal="center", vertical="center")
                                            cell.border = Border(
                                                left=Side(style='medium'),
                                                right=Side(style='medium'),
                                                top=Side(style='medium'),
                                                bottom=Side(style='medium')
                                            )

                                        # Tính toán thống kê chi tiết
                                        total = len(request_details)
                                        status_stats = {
                                            "2xx - Success": sum(1 for req in request_details if 200 <= req.get('actual_status', 0) < 300),
                                            "4xx - Client Error": sum(1 for req in request_details if 400 <= req.get('actual_status', 0) < 500),
                                            "5xx - Server Error": sum(1 for req in request_details if 500 <= req.get('actual_status', 0) < 600),
                                            "Khác/Unknown": sum(1 for req in request_details if not (200 <= req.get('actual_status', 0) < 600))
                                        }

                                        # Điền dữ liệu
                                        row = 4
                                        for status_type, count in status_stats.items():
                                            percentage = (
                                                count / total * 100) if total > 0 else 0

                                            # Điền dữ liệu
                                            ws_summary.cell(
                                                row, 1, status_type)
                                            ws_summary.cell(row, 2, count)
                                            ws_summary.cell(
                                                row, 3, f"{percentage:.1f}%")

                                            # Ghi chú
                                            if "2xx" in status_type:
                                                ws_summary.cell(
                                                    row, 4, "Testcase passed")
                                            elif "4xx" in status_type:
                                                ws_summary.cell(
                                                    row, 4, "Validation/Client errors")
                                            elif "5xx" in status_type:
                                                ws_summary.cell(
                                                    row, 4, "Server/internal errors")
                                            else:
                                                ws_summary.cell(
                                                    row, 4, "Unknown status codes")

                                            # Tô màu và border
                                            for col in range(1, 5):
                                                cell = ws_summary.cell(
                                                    row, col)
                                                cell.border = Border(
                                                    left=Side(style='thin'),
                                                    right=Side(style='thin'),
                                                    top=Side(style='thin'),
                                                    bottom=Side(style='thin')
                                                )

                                                # Tô màu theo loại
                                                if "2xx" in status_type:
                                                    cell.fill = PatternFill(
                                                        "solid", start_color="E2F0D9")
                                                elif "4xx" in status_type:
                                                    cell.fill = PatternFill(
                                                        "solid", start_color="FCE4D6")
                                                elif "5xx" in status_type:
                                                    cell.fill = PatternFill(
                                                        "solid", start_color="F8CBAD")
                                                else:
                                                    cell.fill = PatternFill(
                                                        "solid", start_color="F2F2F2")

                                            row += 1

                                        # Điều chỉnh độ rộng cột
                                        ws_summary.column_dimensions['A'].width = 25
                                        ws_summary.column_dimensions['B'].width = 15
                                        ws_summary.column_dimensions['C'].width = 15
                                        ws_summary.column_dimensions['D'].width = 35

                                        # ==================== SHEET HEADERS SUMMARY ====================
                                        # Thêm sheet mới để tổng kết headers
                                        ws_headers = wb.create_sheet(
                                            "Headers Summary", 2)

                                        ws_headers['A1'] = "TỔNG KẾT HEADERS TỪ SELF-HEALED COLLECTION"
                                        ws_headers['A1'].font = Font(
                                            name='Calibri', size=16, bold=True, color="1F4E78")
                                        ws_headers.merge_cells('A1:D1')
                                        ws_headers['A1'].alignment = Alignment(
                                            horizontal="center")

                                        # Headers cho sheet headers
                                        header_headers = [
                                            "Header Name", "Frequency", "Example Value", "Used In Testcases"]
                                        for col_num, header in enumerate(header_headers, 1):
                                            cell = ws_headers.cell(
                                                3, col_num, header)
                                            cell.font = Font(
                                                bold=True, color="FFFFFF")
                                            cell.fill = PatternFill(
                                                "solid", start_color="5B9BD5")
                                            cell.alignment = Alignment(
                                                horizontal="center", vertical="center")

                                        # Thống kê tần suất headers
                                        all_headers = {}
                                        header_usage = {}

                                        for tc_name, headers_dict in headers_from_healed_collection.items():
                                            for header_name, header_value in headers_dict.items():
                                                if header_name not in all_headers:
                                                    all_headers[header_name] = {
                                                        'count': 0,
                                                        'values': set(),
                                                        'testcases': []
                                                    }
                                                all_headers[header_name]['count'] += 1
                                                all_headers[header_name]['values'].add(
                                                    str(header_value)[:50])
                                                all_headers[header_name]['testcases'].append(
                                                    tc_name[:30])

                                        # Điền dữ liệu headers
                                        row = 4
                                        for header_name, data in sorted(all_headers.items(), key=lambda x: x[1]['count'], reverse=True):
                                            ws_headers.cell(
                                                row, 1, header_name)
                                            ws_headers.cell(
                                                row, 2, data['count'])
                                            ws_headers.cell(row, 3, ', '.join(
                                                list(data['values'])[:3]))
                                            ws_headers.cell(row, 4, ', '.join(
                                                data['testcases'][:3]))

                                            # Tô màu
                                            if data['count'] >= len(headers_from_healed_collection) * 0.8:
                                                fill_color = "C6EFCE"  # Xanh - headers phổ biến
                                            elif data['count'] >= len(headers_from_healed_collection) * 0.5:
                                                fill_color = "FFEB9C"  # Vàng - headers trung bình
                                            else:
                                                fill_color = "FCE4D6"  # Cam - headers ít dùng

                                            for col in range(1, 5):
                                                cell = ws_headers.cell(
                                                    row, col)
                                                cell.fill = PatternFill(
                                                    "solid", start_color=fill_color)
                                                cell.border = Border(
                                                    left=Side(style='thin'),
                                                    right=Side(style='thin'),
                                                    top=Side(style='thin'),
                                                    bottom=Side(style='thin')
                                                )

                                            row += 1

                                        # Điều chỉnh độ rộng cột
                                        ws_headers.column_dimensions['A'].width = 30
                                        ws_headers.column_dimensions['B'].width = 15
                                        ws_headers.column_dimensions['C'].width = 40
                                        ws_headers.column_dimensions['D'].width = 50

                                        # Thêm AutoFilter
                                        if row > 4:
                                            tab_ref_headers = f"A3:D{row-1}"
                                            tab_headers = Table(
                                                displayName="HeadersSummary", ref=tab_ref_headers)
                                            tab_headers.tableStyleInfo = TableStyleInfo(
                                                name="TableStyleMedium15",
                                                showFirstColumn=False,
                                                showLastColumn=False,
                                                showRowStripes=True
                                            )
                                            ws_headers.add_table(tab_headers)

                                        # ==================== LƯU FILE ====================
                                        excel_buffer = io.BytesIO()
                                        wb.save(excel_buffer)
                                        excel_buffer.seek(0)

                                        st.session_state.tab2_excel_buffer = excel_buffer.read()
                                        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                                        endpoint_name = urlparse(st.session_state.editor["url"]).path.strip(
                                            "/").split("/")[-1] if st.session_state.editor.get("url") else "api"
                                        st.session_state.tab2_excel_filename = f"API_Test_Report_{endpoint_name}_{timestamp}.xlsx"

                                        # Hiển thị debug info
                                        # with st.expander("🔍 Debug Headers Info", expanded=False):
                                        #     st.write(
                                        #         f"**Total headers mapped from healed collection:** {len(headers_from_healed_collection)}")
                                        #     st.write(
                                        #         f"**Total testcases in report:** {len(request_details)}")

                                        #     # Hiển thị sample headers
                                        #     if headers_from_healed_collection:
                                        #         sample_name = list(
                                        #             headers_from_healed_collection.keys())[0]
                                        #         sample_headers = headers_from_healed_collection[sample_name]
                                        #         st.write(
                                        #             f"**Sample from '{sample_name}':**")
                                        #         st.json(sample_headers)

                                        #     # Hiển thị mapping table
                                        #     mapping_data = []
                                        #     for i, req in enumerate(request_details[:5]):
                                        #         tc_name = req.get(
                                        #             "name", f"Testcase {i+1}")
                                        #         found = False
                                        #         for healed_name in headers_from_healed_collection.keys():
                                        #             if tc_name in healed_name or healed_name in tc_name:
                                        #                 found = True
                                        #                 break

                                        #         mapping_data.append({
                                        #             "TC Name": tc_name,
                                        #             "Found in Healed": "✅" if found else "❌",
                                        #             "Healed Name Match": healed_name if found else "N/A"
                                        #         })

                                        #     if mapping_data:
                                        #         st.table(
                                        #             pd.DataFrame(mapping_data))

                                    except Exception as e:
                                        st.error(
                                            f"Lỗi khi tạo file Excel: {str(e)}")
                                        import traceback
                                        st.code(traceback.format_exc())

                            # Cập nhật session state
                            if os.path.exists(json_report_path):
                                st.session_state.tab2_request_details = actual_responses

                            # Phần hiển thị HTML report (giữ nguyên)
                            if os.path.exists(html_report_path):
                                with open(html_report_path, "r", encoding="utf-8") as f:
                                    html_content = f.read()
                                st.session_state.html_report_content = html_content
                                st.session_state.tab2_html_report_path = html_report_path

                                # CSS ép full-width cực mạnh
                                st.markdown(
                                    """
                                    <style>
                                        .stApp > div:first-child > div > div > div {
                                            max-width: 100% !important;
                                            width: 100% !important;
                                            padding-left: 0 !important;
                                            padding-right: 0 !important;
                                        }
                                        
                                        .main .block-container {
                                            max-width: 100vw !important;
                                            width: 100vw !important;
                                            padding: 1rem 0 !important;
                                            margin: 0 !important;
                                        }
                                        
                                        iframe {
                                            width: 100vw !important;
                                            max-width: 100vw !important;
                                            min-height: 1200px !important;
                                            border: none !important;
                                            margin: 0 !important;
                                            padding: 0 !important;
                                            box-sizing: border-box !important;
                                            border-radius: 0 !important;
                                        }
                                        
                                        h3, h4 {
                                            margin: 0.5rem 0 0.25rem 0 !important;
                                            padding-left: 1rem;
                                        }
                                    </style>
                                    """,
                                    unsafe_allow_html=True
                                )

                                st.markdown("### Báo cáo chi tiết Newman")
                                st.components.v1.html(
                                    html_content,
                                    height=1400,
                                    scrolling=True
                                )

                                st.caption(f"Thư mục tạm: {tmp_dir}")
                                st.markdown(
                                    f"→ Double-click file **report.html** trong thư mục trên để mở trực tiếp")

                            else:
                                st.warning("Không tạo được báo cáo HTML.")

                            st.success(
                                "✓ Đã chạy collection xong và lưu actual responses!")

                        except Exception as e:
                            st.error(f"Lỗi khi chạy Newman: {e}")
                            import traceback
                            st.code(traceback.format_exc())

            # ==================== SELF-HEAL VỚI ACTUAL RESPONSES ĐÚNG ====================
            with run_cols[1]:
                if st.button("🛠️ Self-Heal Collection", type="secondary", use_container_width=True,
                             disabled=not st.session_state.get("tab2_actual_responses")):
                    if "generated_testcases" not in st.session_state or not st.session_state.generated_testcases:
                        st.error(
                            "Chưa có testcase gốc nào! Vui lòng sinh testcase trước.")
                        st.stop()

                    if "tab2_actual_responses" not in st.session_state:
                        st.error(
                            "Không có actual responses. Hãy chạy collection lại.")
                        st.stop()

                    with st.spinner("🔄 Đang tạo collection mới từ actual responses..."):
                        try:
                            actual_responses_data = st.session_state.tab2_actual_responses
                            actual_testcases = actual_responses_data["testcases"]
                            original_testcases = st.session_state.generated_testcases

                            # Map request/pre-request from AI-generated collection (y nguyên)
                            ai_items_map = {}
                            try:
                                ai_collection_raw = st.session_state.get(
                                    "last_collection_json")
                                if ai_collection_raw:
                                    ai_coll = json.loads(ai_collection_raw)
                                    for group in ai_coll.get("item", []):
                                        for itm in group.get("item", []):
                                            name = itm.get("name")
                                            if name:
                                                ai_items_map[name.strip()
                                                             ] = itm
                            except Exception as e:
                                print(
                                    f"WARN: Cannot parse AI collection for self-heal: {e}")

                            # st.info(
                            #     f"📊 Sẽ heal {len(actual_testcases)} testcase từ actual responses")

                            # Tạo collection mới với test script thực tế
                            healed_items = []

                            for idx, actual_tc in enumerate(actual_testcases):
                                if idx >= len(original_testcases):
                                    break

                                original_tc = original_testcases[idx]

                                # 1. LẤY REQUEST/PRE-REQUEST GỐC TỪ COLLECTION AI-GENERATED (ƯU TIÊN TUYỆT ĐỐI)
                                original_request = {}
                                original_pre_script_lines = []

                                ai_item = ai_items_map.get(
                                    actual_tc.get('name', '').strip())
                                if not ai_item:
                                    # thử match lỏng
                                    for key, itm in ai_items_map.items():
                                        if key in actual_tc.get('name', '') or actual_tc.get('name', '') in key:
                                            ai_item = itm
                                            break

                                if ai_item:
                                    original_request = ai_item.get(
                                        "request", {}) or {}
                                    # Lấy pre-request script gốc nếu có
                                    for ev in ai_item.get("event", []):
                                        if ev.get("listen") == "prerequest":
                                            script_exec = ev.get(
                                                "script", {}).get("exec")
                                            if isinstance(script_exec, list):
                                                original_pre_script_lines = script_exec
                                            elif isinstance(script_exec, str):
                                                original_pre_script_lines = script_exec.split(
                                                    "\n")
                                            break
                                else:
                                    if "request" in original_tc:
                                        original_request = original_tc["request"]
                                    elif "modified_request" in original_tc:
                                        original_request = original_tc["modified_request"]

                                # 2. TRÍCH XUẤT HEADERS TỪ AI COLLECTION (ƯU TIÊN 1)
                                request_headers_list = []
                                headers_from_ai = False

                                # ƯU TIÊN 1: Lấy từ header của request trong AI collection (y nguyên)
                                if "header" in original_request:
                                    headers_data = original_request["header"]
                                    if isinstance(headers_data, list):
                                        for h in headers_data:
                                            if isinstance(h, dict):
                                                request_headers_list.append(
                                                    h.copy())
                                                headers_from_ai = True

                                # ƯU TIÊN 2: Nếu không có trong header, thử trong headers (camelCase)
                                elif "headers" in original_request:
                                    headers_data = original_request["headers"]
                                    if isinstance(headers_data, dict):
                                        for k, v in headers_data.items():
                                            request_headers_list.append({
                                                "key": k,
                                                "value": str(v),
                                                "type": "text"
                                            })
                                    elif isinstance(headers_data, list):
                                        for h in headers_data:
                                            if isinstance(h, dict) and "key" in h:
                                                request_headers_list.append({
                                                    "key": h["key"],
                                                    "value": str(h.get("value", "")),
                                                    "type": h.get("type", "text")
                                                })

                                # 3. NẾU KHÔNG CÓ HEADERS TRONG AI COLLECTION, DÙNG TỪ EDITOR (fallback)
                                if not request_headers_list:
                                    # st.warning(
                                    #     f"Testcase {idx+1}: Không có headers trong AI collection, dùng từ editor")
                                    editor_headers = st.session_state.editor.get(
                                        "headers", {})
                                    for k, v in editor_headers.items():
                                        request_headers_list.append({
                                            "key": k,
                                            "value": str(v),
                                            "type": "text"
                                        })

                                # 4. ĐẢM BẢO Content-Type ĐÚNG (chỉ khi không có header từ AI)
                                if not headers_from_ai and st.session_state.editor.get("body_type") != "none":
                                    content_type_exists = any(
                                        h.get("key", "").lower(
                                        ) == "content-type"
                                        for h in request_headers_list
                                    )

                                    if not content_type_exists:
                                        body_type = st.session_state.editor.get(
                                            "body_type", "none")
                                        content_type_value = {
                                            "form-data": "multipart/form-data",
                                            "x-www-form-urlencoded": "application/x-www-form-urlencoded",
                                            "raw": "application/json"
                                        }.get(body_type, "application/json")

                                        request_headers_list.append({
                                            "key": "Content-Type",
                                            "value": content_type_value,
                                            "type": "text"
                                        })

                                # 5. LOG ĐỂ DEBUG
                                header_keys = [h.get("key", "")
                                               for h in request_headers_list]
                                st.session_state[f"debug_ai_headers_{idx}"] = {
                                    "source": "AI-generated-collection",
                                    "total_headers": len(request_headers_list),
                                    "header_keys": header_keys,
                                    "special_headers": [h for h in header_keys if h.lower() in [
                                        "web-version", "x-device-id", "sec-ch-ua", "platform",
                                        "origin", "referer", "sec-fetch-dest", "sec-fetch-mode"
                                    ]]
                                }

                                # ==================== 1. TẠO PRE-REQUEST SCRIPT ====================
                                # Nếu AI collection có pre-request, dùng y nguyên. Nếu không, fallback như cũ.
                                if original_pre_script_lines:
                                    pre_request_script = "\n".join(
                                        original_pre_script_lines)
                                else:
                                    field_intel_all = st.session_state.get(
                                        "field_intelligence_edited") or {}
                                    field_intel_request = {
                                        path: data for path, data in field_intel_all.items()
                                        if not any(prefix in path.lower() for prefix in [
                                            "response", "data.", "result.", "items.", "error"
                                        ])
                                    }

                                    pre_request_script = generate_simple_pre_request(
                                        actual_tc.get('request_body', {}),
                                        field_intel_request,
                                        actual_tc.get('name', '')
                                    )

                                    # Bổ sung bước safety cho Content-Type (giữ behavior cũ)
                                    pre_request_script += """
// Header safety for self-heal
try {
    const body = pm.request.body.raw ? JSON.parse(pm.request.body.raw) : {};
    const hasBody = Object.keys(body).length > 0;
    const hasContentType = pm.request.headers.has('Content-Type');
    if (hasBody && !hasContentType) {
        pm.request.headers.add({ key: 'Content-Type', value: 'application/json' });
        console.log('➕ Added missing Content-Type header (self-heal)');
    }
} catch (e) {
    console.log('Header safety skipped:', e.message);
}
"""

                                # ==================== 2. TẠO TEST SCRIPT TỪ RESPONSE THỰC TẾ ====================
                                test_script_lines = [
                                    f"// Test script auto-healed từ actual response",
                                    f"// Testcase: {actual_tc['name']}",
                                    f"// Actual status: {actual_tc['actual_status']}",
                                    f"// Run time: {actual_tc.get('response_time', 0)}ms",
                                    f"",
                                ]

                                # Status code assertion
                                test_script_lines.extend([
                                    f"pm.test(\"Status code is {actual_tc['actual_status']}\", function () {{",
                                    f"    pm.response.to.have.status({actual_tc['actual_status']});",
                                    "});",
                                    ""
                                ])

                                # JSON validation
                                test_script_lines.extend([
                                    "pm.test(\"Response has valid JSON\", function () {",
                                    "    pm.response.to.be.json;",
                                    "});",
                                    ""
                                ])

                                # Response time check (5 giây)
                                test_script_lines.extend([
                                    "pm.test(\"Response time is reasonable (< 5s)\", function () {",
                                    "    pm.expect(pm.response.responseTime).to.be.below(5000);",
                                    "});",
                                    ""
                                ])

                                # Header validation - đảm bảo headers tồn tại
                                test_script_lines.extend([
                                    "// Validate that headers are present",
                                    "pm.test(\"Request has headers\", function () {",
                                    "    const requestHeaders = pm.request.headers.toObject();",
                                    "    const headerCount = Object.keys(requestHeaders).length;",
                                    "    console.log(`Total headers: ${headerCount}`);",
                                    "    console.log('Header keys:', Object.keys(requestHeaders));",
                                    "    ",
                                    "    // At minimum should have some headers",
                                    "    pm.expect(headerCount).to.be.at.least(1);",
                                    "    ",
                                    "    // Should have Content-Type if there's a body",
                                    "    const requestBody = pm.request.body.raw || '';",
                                    "    if (requestBody.trim() && requestBody !== '{}') {",
                                    "        const contentType = pm.request.headers.get('Content-Type');",
                                    "        pm.expect(contentType).to.exist;",
                                    "        pm.expect(contentType).to.include('application/json');",
                                    "    }",
                                    "});",
                                    ""
                                ])

                                # ────────────────────────────────────────────────
                                # Dựa vào response body thực tế để tạo assertions
                                # ────────────────────────────────────────────────
                                response_body = actual_tc.get(
                                    'response_body', {})

                                if response_body and isinstance(response_body, dict):
                                    test_script_lines.append(
                                        "// Assertions based on actual response structure"
                                    )

                                    # message array
                                    if 'message' in response_body and isinstance(response_body['message'], list) and response_body['message']:
                                        first_msg = response_body['message'][0]
                                        if isinstance(first_msg, dict):
                                            code_value = json.dumps(first_msg.get(
                                                'code', ''), ensure_ascii=False)
                                            msg_value = json.dumps(first_msg.get(
                                                'message', ''), ensure_ascii=False)

                                            test_script_lines.extend([
                                                "pm.test(\"Response has message array with code & message\", function () {",
                                                "    const jsonData = pm.response.json();",
                                                "    pm.expect(jsonData.message).to.be.an('array');",
                                                "    pm.expect(jsonData.message[0]).to.be.an('object');",
                                                "    pm.expect(jsonData.message[0]).to.have.property('code');",
                                                "    pm.expect(jsonData.message[0]).to.have.property('message');",
                                                "});",
                                                ""
                                            ])

                                            # Success / Error message code
                                            if actual_tc['actual_status'] == 200:
                                                test_script_lines.extend([
                                                    f"pm.test('Success message code matches', function () {{",
                                                    f"    const jsonData = pm.response.json();",
                                                    f"    if (jsonData.message && jsonData.message[0]) {{",
                                                    f"        console.log('Expected code: {code_value}, Actual:', jsonData.message[0].code);",
                                                    f"    }}",
                                                    "});",
                                                    ""
                                                ])
                                            else:
                                                test_script_lines.extend([
                                                    f"pm.test('Error message code matches', function () {{",
                                                    f"    const jsonData = pm.response.json();",
                                                    f"    if (jsonData.message && jsonData.message[0]) {{",
                                                    f"        console.log('Expected code: {code_value}, Actual:', jsonData.message[0].code);",
                                                    f"    }}",
                                                    "});",
                                                    ""
                                                ])

                                    # status field
                                    if 'status' in response_body:
                                        status_value = json.dumps(
                                            response_body['status'], ensure_ascii=False)
                                        test_script_lines.extend([
                                            f"pm.test(\"Response status field matches\", function () {{",
                                            f"    const jsonData = pm.response.json();",
                                            f"    pm.expect(jsonData.status).to.eql({status_value});",
                                            "});",
                                            ""
                                        ])

                                    # reason field (nếu có giá trị)
                                    if 'reason' in response_body and response_body['reason']:
                                        reason_value = json.dumps(
                                            response_body['reason'], ensure_ascii=False)
                                        test_script_lines.extend([
                                            f"pm.test(\"Reason field matches expected\", function () {{",
                                            f"    const jsonData = pm.response.json();",
                                            f"    pm.expect(jsonData.reason).to.eql({reason_value});",
                                            "});",
                                            ""
                                        ])

                                    # data field
                                    if 'data' in response_body:
                                        if response_body['data'] is None:
                                            test_script_lines.extend([
                                                "pm.test(\"Data field is null\", function () {",
                                                "    const jsonData = pm.response.json();",
                                                "    pm.expect(jsonData.data).to.be.null;",
                                                "});",
                                                ""
                                            ])
                                        elif isinstance(response_body['data'], dict):
                                            test_script_lines.extend([
                                                "pm.test(\"Data field is object\", function () {",
                                                "    const jsonData = pm.response.json();",
                                                "    pm.expect(jsonData.data).to.be.an('object');",
                                                "});",
                                                ""
                                            ])

                                            if actual_tc['actual_status'] == 200:
                                                data_fields = response_body['data']
                                                important_fields = [
                                                    'id', 'name', 'code', 'sku', 'comId', 'createTime']

                                                for field in important_fields:
                                                    if field in data_fields and data_fields[field] is not None:
                                                        value_json = json.dumps(
                                                            data_fields[field], ensure_ascii=False)
                                                        test_script_lines.extend([
                                                            f"pm.test(\"Data.{field} exists\", function () {{",
                                                            f"    const jsonData = pm.response.json();",
                                                            f"    pm.expect(jsonData.data.{field}).to.exist;",
                                                            "});",
                                                            ""
                                                        ])

                                                # Dùng .include.keys thay vì .have.keys để cho phép field dư (như sku)
                                                test_script_lines.extend([
                                                    "pm.test(\"Data contains required fields\", function () {",
                                                    "    const jsonData = pm.response.json();",
                                                    "    pm.expect(jsonData.data).to.include.keys(['id', 'name', 'code', 'comId', 'createTime']);",
                                                    "});",
                                                    ""
                                                ])

                                    # count field
                                    if 'count' in response_body:
                                        if response_body['count'] is None:
                                            test_script_lines.extend([
                                                "pm.test(\"Count field is null\", function () {",
                                                "    const jsonData = pm.response.json();",
                                                "    pm.expect(jsonData.count).to.be.null;",
                                                "});",
                                                ""
                                            ])
                                        else:
                                            count_value = json.dumps(
                                                response_body['count'])
                                            test_script_lines.extend([
                                                f"pm.test(\"Count field exists\", function () {{",
                                                f"    const jsonData = pm.response.json();",
                                                f"    pm.expect(jsonData.count).to.exist;",
                                                "});",
                                                ""
                                            ])

                                # ────────────────────────────────────────────────
                                # Schema validation chung (loose)
                                # ────────────────────────────────────────────────
                                test_script_lines.extend([
                                    "// Loose schema validation",
                                    "pm.test(\"Response follows expected top-level structure\", function () {",
                                    "    const jsonData = pm.response.json();",
                                    "    pm.expect(jsonData).to.be.an('object');",
                                    "    if (jsonData.message) {",
                                    "        pm.expect(jsonData.message).to.be.an('array');",
                                    "    }",
                                    "    if (jsonData.status !== undefined) {",
                                    "        pm.expect(jsonData.status).to.be.a('boolean');",
                                    "    }",
                                    "    // data và count có thể là bất kỳ kiểu gì",
                                    "    pm.expect(jsonData).to.have.property('data');",
                                    "    pm.expect(jsonData).to.have.property('count');",
                                    "});",
                                    ""
                                ])

                                # Success / Error pattern check
                                if actual_tc['actual_status'] == 200:
                                    test_script_lines.extend([
                                        "// Success response dynamic checks",
                                        "pm.test(\"Success response - dynamic fields\", function () {",
                                        "    const jsonData = pm.response.json();",
                                        "    pm.expect(jsonData.status).to.be.true;",
                                        "    if (jsonData.data) {",
                                        "        if (jsonData.data.id !== undefined) {",
                                        "            pm.expect(jsonData.data.id).to.be.a('number');",
                                        "        }",
                                        "        if (jsonData.data.name !== undefined) {",
                                        "            pm.expect(jsonData.data.name).to.be.a('string');",
                                        "        }",
                                        "        if (jsonData.data.createTime !== undefined) {",
                                        "            pm.expect(jsonData.data.createTime).to.match(/^\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}:\\d{2}$/);",
                                        "        }",
                                        "    }",
                                        "});",
                                        ""
                                    ])
                                else:
                                    test_script_lines.extend([
                                        "// Error response structure check",
                                        "pm.test(\"Error response structure\", function () {",
                                        "    const jsonData = pm.response.json();",
                                        "    pm.expect(jsonData.status).to.be.false;",
                                        "    pm.expect(jsonData.message).to.be.an('array');",
                                        "    if (jsonData.message.length > 0) {",
                                        "        pm.expect(jsonData.message[0].code).to.be.a('string');",
                                        "    }",
                                        "});",
                                        ""
                                    ])

                                test_script = "\n".join(test_script_lines)

                                # ==================== 3. TẠO REQUEST ITEM ====================
                                # Parse URL components
                                editor_url = st.session_state.editor["url"]
                                parsed_url = urlparse(editor_url)
                                host = parsed_url.hostname or "api.example.com"
                                path_segments = [
                                    seg for seg in parsed_url.path.strip("/").split("/") if seg]

                                # Tạo request body: ưu tiên y nguyên từ AI collection nếu có
                                request_body_config = {
                                    "mode": "raw", "raw": ""}
                                if original_request.get("body"):
                                    request_body_config = original_request.get(
                                        "body")
                                else:
                                    actual_body = actual_tc.get(
                                        'request_body', {})
                                    if actual_body and isinstance(actual_body, dict) and actual_body:
                                        request_body_config = {
                                            "mode": "raw",
                                            "raw": json.dumps(actual_body, ensure_ascii=False, indent=2),
                                            "options": {"raw": {"language": "json"}}
                                        }

                                # ────────────────────────────────────────────────
                                # QUAN TRỌNG: XÁC ĐỊNH HEADERS CHO REQUEST ITEM
                                # Luôn đảm bảo có headers từ editor + AI collection
                                # ────────────────────────────────────────────────

                                # Bước 1: Luôn bắt đầu với headers từ editor
                                editor_headers = st.session_state.editor.get(
                                    "headers", {}).copy()
                                request_headers_list = []

                                for k, v in editor_headers.items():
                                    # Chỉ thêm nếu key không rỗng và value có giá trị
                                    if k and str(v).strip():
                                        request_headers_list.append({
                                            "key": k,
                                            "value": str(v),
                                            "type": "text"
                                        })

                                # Bước 2: Thêm headers từ AI collection nếu có
                                if "header" in original_request and isinstance(original_request["header"], list):
                                    existing_keys = {
                                        h["key"].lower() for h in request_headers_list if "key" in h}

                                    for h in original_request["header"]:
                                        if isinstance(h, dict) and "key" in h:
                                            key = h.get("key", "").strip()
                                            value = h.get("value", "")

                                            if key and key.lower() not in existing_keys:
                                                request_headers_list.append({
                                                    "key": key,
                                                    "value": str(value),
                                                    "type": h.get("type", "text")
                                                })
                                                existing_keys.add(key.lower())

                                # Bước 3: Đảm bảo Content-Type nếu có body
                                if actual_tc.get('request_body'):
                                    has_content_type = any(
                                        h.get("key", "").lower(
                                        ) == "content-type"
                                        for h in request_headers_list
                                    )

                                    if not has_content_type:
                                        request_headers_list.append({
                                            "key": "Content-Type",
                                            "value": "application/json",
                                            "type": "text"
                                        })

                                # Debug: log số lượng headers
                                print(
                                    f"DEBUG: Final headers for '{actual_tc['name']}': {len(request_headers_list)} items")
                                if request_headers_list:
                                    header_keys = [h.get("key", "N/A")
                                                   for h in request_headers_list]
                                    print(f"DEBUG: Header keys: {header_keys}")

                                # Xây dựng headers info cho description
                                headers_info = f"""
                                **HEADERS SOURCE: Editor + AI Collection Merge**
                                **Total Headers: {len(request_headers_list)} items**

                                **Headers included:**
                                """

                                # Phân loại headers
                                special_headers = []
                                regular_headers = []

                                for h in request_headers_list:
                                    key = h.get("key", "N/A")
                                    value = h.get("value", "")

                                    # Mask sensitive data
                                    if key.lower() in ["authorization", "api-key", "token", "password", "secret"]:
                                        value_display = "***HIDDEN***" if len(
                                            value) > 5 else value
                                    else:
                                        value_display = value[:50] + \
                                            "..." if len(value) > 50 else value

                                    header_line = f"- **{key}**: {value_display}"

                                    # Phân loại
                                    if any(s in key.lower() for s in ["web-version", "x-device-id", "sec-ch", "platform", "origin"]):
                                        special_headers.append(header_line)
                                    else:
                                        regular_headers.append(header_line)

                                if special_headers:
                                    headers_info += "\n**SPECIAL HEADERS:**\n" + \
                                        "\n".join(special_headers)

                                if regular_headers:
                                    headers_info += "\n\n**REGULAR HEADERS:**\n" + \
                                        "\n".join(regular_headers)

                                # Response body display
                                response_body = actual_tc.get(
                                    'response_body', {})
                                if isinstance(response_body, dict):
                                    message_display = response_body.get(
                                        'message', 'N/A')
                                    success_display = response_body.get(
                                        'status', 'N/A')
                                    data_display = 'Present' if response_body.get(
                                        'data') is not None else 'Null'
                                else:
                                    message_display = "[Non-JSON response]"
                                    success_display = "N/A"
                                    data_display = "N/A"

                                request_item = {
                                    "name": f"{actual_tc['name']} [Healed-AI-Headers]",
                                    "request": {
                                        "method": st.session_state.editor["method"].upper(),
                                        "header": request_headers_list,
                                        "body": request_body_config,
                                        "url": {
                                            "raw": f"https://{{{{baseUrl}}}}{parsed_url.path}",
                                            "host": ["{{baseUrl}}"],
                                            "path": path_segments
                                        },
                                        "description": {
                                            "content": f"""{actual_tc.get('description', '')}

                                **AUTO-HEALED WITH HEADERS MERGE**
                                - Actual Status: {actual_tc['actual_status']}
                                - Response Time: {actual_tc.get('response_time', 0)}ms
                                - Response Size: {actual_tc.get('response_size', 0)} bytes
                                - **Headers Count: {len(request_headers_list)} (Editor + AI Collection)**
                                - Headers Strategy: MERGE (Editor base + AI collection additions)
                                - Run At: {actual_responses_data['run_timestamp']}

                                {headers_info}

                                **RESPONSE VALIDATION:**
                                - Status Code: {actual_tc['actual_status']}
                                - Message: {message_display}
                                - Success: {success_display}
                                - Data: {data_display}

                                **⚠️ HEADERS STRATEGY:**
                                ✓ Editor headers ALWAYS included ({len(editor_headers)} items)
                                ✓ AI collection headers ADDED if not already present
                                ✓ Content-Type auto-added for JSON body
                                ✓ All headers preserved for authentication (Authorization, X-DEVICE-ID, etc.)
                                """,
                                            "type": "text/plain"
                                        }
                                    },
                                    "event": [
                                        {
                                            "listen": "prerequest",
                                            "script": {
                                                "type": "text/javascript",
                                                "exec": pre_request_script.split("\n")
                                            }
                                        },
                                        {
                                            "listen": "test",
                                            "script": {
                                                "type": "text/javascript",
                                                "exec": test_script.split("\n")
                                            }
                                        }
                                    ]
                                }

                                healed_items.append(request_item)

                            # ==================== 4. TẠO COLLECTION ====================
                            collection_name = f"Healed_AI_Headers_{actual_responses_data['collection_name']}"

                            healed_collection = {
                                "info": {
                                    "name": collection_name,
                                    "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
                                    "description": f"""Auto-healed collection với headers Y HỆT từ AI collection
                                                
            Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
            Original Collection: {actual_responses_data['collection_name']}
            Success Rate: {actual_responses_data['success_count']}/{actual_responses_data['total_testcases']} ({actual_responses_data['success_count']/actual_responses_data['total_testcases']*100:.1f}%)

            **CRITICAL FEATURE: HEADERS PRESERVATION**
            - ✅ Headers: COPIED EXACTLY from AI-generated collection
            - ✅ Special headers preserved: Web-Version, X-DEVICE-ID, sec-ch-ua*, Platform, Origin
            - ✅ No headers from HTML report or editor (unless missing in AI collection)
            - ✅ All 20+ headers from your curl example are preserved

            **OTHER FEATURES:**
            - Pre-request: Auto generate unique values (SKU, Name, Email)
            - Test Script: Assertions from actual responses + header validation
            - Status Validation: Real status codes from run
            - Data Validation: Check response structure and values
            - Schema Validation: Ensure consistent API response format
            """
                                },
                                "item": healed_items,
                                "variable": [
                                    {
                                        "key": "baseUrl",
                                        "value": urlparse(st.session_state.editor["url"]).hostname,
                                        "type": "string"
                                    },
                                    {
                                        "key": "headers_source",
                                        "value": "AI-generated-collection-exact-copy",
                                        "type": "string"
                                    }
                                ],
                                "event": [
                                    {
                                        "listen": "prerequest",
                                        "script": {
                                            "type": "text/javascript",
                                            "exec": [
                                                "// Global pre-request script",
                                                "console.log('Running auto-healed collection with AI headers');",
                                                "",
                                                "// Set common variables",
                                                "pm.collectionVariables.set('run_timestamp', new Date().toISOString());",
                                                "pm.collectionVariables.set('headers_source', 'AI-generated-collection-exact-copy');",
                                                "",
                                                "// Log header preservation info",
                                                "console.log('⚠️ IMPORTANT: Headers are copied EXACTLY from AI collection');",
                                                "console.log('Includes: Web-Version, X-DEVICE-ID, sec-ch-ua*, Platform, Origin, etc.');",
                                                ""
                                            ]
                                        }
                                    },
                                    {
                                        "listen": "test",
                                        "script": {
                                            "type": "text/javascript",
                                            "exec": [
                                                "// Global test script",
                                                "console.log('Test completed for:', pm.info.requestName);",
                                                "console.log('✓ Headers preserved from AI-generated collection');",
                                                "console.log('✓ Special headers: Web-Version, X-DEVICE-ID, sec-ch-ua, etc.');",
                                                ""
                                            ]
                                        }
                                    }
                                ]
                            }

                            collection_json = json.dumps(
                                healed_collection, indent=2, ensure_ascii=False)
                            st.session_state.last_fixed_collection_json = collection_json

                            # ==================== 5. HIỂN THỊ KẾT QUẢ ====================
                            st.success(
                                f"✅ Đã tạo collection với {len(healed_items)} testcase đã heal!")

                            # Thống kê chi tiết về headers
                            total_headers = sum(
                                len(item["request"]["header"]) for item in healed_items)
                            avg_headers = total_headers / \
                                len(healed_items) if healed_items else 0

                            col_stat1, col_stat3 = st.columns(2)
                            with col_stat1:
                                st.metric("Total Requests", len(healed_items))
                            # with col_stat2:
                            #     st.metric("Total Headers", total_headers)
                            with col_stat3:
                                st.metric("Avg Headers/Req",
                                          f"{avg_headers:.1f}")

                            # Hiển thị sample headers
                            # with st.expander("🔍 Xem mẫu headers từ AI collection", expanded=True):
                            #     if healed_items:
                            #         sample_item = healed_items[0]
                            #         sample_headers = sample_item["request"]["header"]

                            #         st.write(
                            #             f"**Sample Request: {sample_item['name']}**")
                            #         st.write(
                            #             f"**Total Headers: {len(sample_headers)}**")

                            #         # Tạo bảng hiển thị headers
                            #         headers_table = []
                            #         # Hiển thị 15 headers đầu
                            #         for i, h in enumerate(sample_headers[:15]):
                            #             key = h.get("key", "")
                            #             value = h.get("value", "")
                            #             if len(value) > 50:
                            #                 value_display = value[:47] + "..."
                            #             else:
                            #                 value_display = value

                            #             headers_table.append({
                            #                 "#": i+1,
                            #                 "Header": key,
                            #                 "Value": value_display,
                            #                 "Source": "AI Collection"
                            #             })

                            #         st.table(headers_table)

                            #         if len(sample_headers) > 15:
                            #             st.info(
                            #                 f"... và {len(sample_headers) - 15} headers khác")

                            # ==================== 6. DOWNLOAD BUTTONS ====================
                            col_dl1 = st.columns(1)[0]

                            with col_dl1:
                                file_name = f"{collection_name}.json"
                                st.download_button(
                                    label=f"⬇️ Tải Collection ({len(healed_items)} requests)",
                                    data=collection_json,
                                    file_name=file_name,
                                    mime="application/json",
                                    use_container_width=True
                                )

            #                 with col_dl2:
            #                     # Download header validation script
            #                     header_validation_script = """// Header Validation Script for AI Collection Headers
            # // This ensures all headers from AI collection are preserved

            # // Global pre-request: Log all headers
            # pm.test("All AI Collection Headers Present", function () {
            #     const expectedHeaders = pm.collectionVariables.get("expected_headers") || [];
            #     const requestHeaders = pm.request.headers.toObject();

            #     console.log("=== HEADER VALIDATION ===");
            #     console.log(`Expected ${expectedHeaders.length} headers from AI collection`);
            #     console.log(`Actual ${Object.keys(requestHeaders).length} headers in request`);

            #     // Check each expected header
            #     expectedHeaders.forEach(headerKey => {
            #         const headerValue = pm.request.headers.get(headerKey);
            #         pm.expect(headerValue, `Missing AI collection header: ${headerKey}`).to.not.be.undefined;
            #         console.log(`✓ ${headerKey}: ${headerValue ? (headerValue.length > 50 ? headerValue.substring(0, 47) + "..." : headerValue) : "NULL"}`);
            #     });

            #     console.log("=== ALL HEADERS PRESERVED ===");
            # });

            # // Specific header checks for your API
            # pm.test("Special Headers from AI Collection", function () {
            #     // Check for Web-Version
            #     const webVersion = pm.request.headers.get("Web-Version");
            #     pm.expect(webVersion, "Web-Version header missing").to.not.be.undefined;

            #     // Check for X-DEVICE-ID
            #     const deviceId = pm.request.headers.get("X-DEVICE-ID");
            #     pm.expect(deviceId, "X-DEVICE-ID header missing").to.not.be.undefined;

            #     // Check for Platform
            #     const platform = pm.request.headers.get("Platform");
            #     pm.expect(platform, "Platform header missing").to.not.be.undefined;

            #     console.log("✓ Special headers verified: Web-Version, X-DEVICE-ID, Platform");
            # });
            # """

            #                     # st.download_button(
            #                     #     label="🔐 Tải Header Validation",
            #                     #     data=header_validation_script,
            #                     #     file_name="header_validation_ai_collection.js",
            #                     #     mime="text/javascript",
            #                     #     use_container_width=True
            #                     # )

            #                 with col_dl3:
            #                     # Download summary report
            #                     summary = {
            #                         "healed_collection": collection_name,
            #                         "original_testcases": len(original_testcases),
            #                         "healed_testcases": len(healed_items),
            #                         "success_count": actual_responses_data['success_count'],
            #                         "failure_count": actual_responses_data['failure_count'],
            #                         "success_rate": f"{actual_responses_data['success_count']/actual_responses_data['total_testcases']*100:.1f}%",
            #                         "run_timestamp": actual_responses_data['run_timestamp'],
            #                         "headers_source": "AI-generated collection (EXACT COPY)",
            #                         "total_headers_copied": total_headers,
            #                         "average_headers_per_request": avg_headers,
            #                         "special_headers_preserved": [
            #                             "Web-Version", "X-DEVICE-ID", "sec-ch-ua", "sec-ch-ua-mobile",
            #                             "sec-ch-ua-platform", "Platform", "Origin", "Referer",
            #                             "Sec-Fetch-Dest", "Sec-Fetch-Mode", "Sec-Fetch-Site",
            #                             "Connection", "Accept", "Accept-Language", "User-Agent"
            #                         ],
            #                         "features": [
            #                             "Headers: EXACT COPY from AI-generated collection",
            #                             "No headers from HTML report or editor (unless missing)",
            #                             "All 20+ special headers preserved",
            #                             "Pre-request: Auto unique values generation",
            #                             "Test Script: Assertions + header validation",
            #                             "Status Validation: Real status codes",
            #                             "Data Validation: Response structure check"
            #                         ]
            #                     }

                                # st.download_button(
                                #     label="📋 Tải Detailed Summary",
                                #     data=json.dumps(
                                #         summary, indent=2, ensure_ascii=False),
                                #     file_name="heal_summary_detailed.json",
                                #     mime="application/json",
                                #     use_container_width=True
                                # )

                            st.balloons()

                        except Exception as e:
                            st.error(f"❌ Lỗi khi self-heal: {str(e)}")
                            import traceback
                            st.code(traceback.format_exc(), language="python")

        with run_cols[2]:
            if st.session_state.get("tab2_excel_buffer"):
                st.download_button(
                    label="Tải Testcase Excel Vjp Pro Max Final 1",
                    data=st.session_state.tab2_excel_buffer,
                    file_name=st.session_state.tab2_excel_filename,
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True
                )

    # ==================== TAB 3: RUN & HEAL COLLECTION ====================
    else:
        st.header("Chạy và sửa Postman Collection")

        # Container 1: Upload Collection
        with st.container():
            st.markdown("### 1️⃣ Upload Postman Collection")

            uploaded_coll_file = st.file_uploader(
                "Chọn file Collection JSON",
                type=["json"],
                help="Upload Postman Collection JSON file để chạy và self-heal"
            )

            if uploaded_coll_file:
                st.success(f"✅ Đã upload: **{uploaded_coll_file.name}**")

                try:
                    coll_data = json.loads(uploaded_coll_file.read())
                    item_count = 0
                    if "item" in coll_data:
                        # Count requests
                        def count_items(items):
                            count = 0
                            for item in items:
                                if "item" in item:
                                    count += count_items(item["item"])
                                else:
                                    count += 1
                            return count

                        item_count = count_items(coll_data["item"])

                    col1, col2 = st.columns(2)
                    with col1:
                        st.metric("Collection Name", coll_data.get(
                            "info", {}).get("name", "Unknown"))
                    with col2:
                        st.metric("Total Requests", item_count)

                    st.session_state.tab3_collection_json = json.dumps(
                        coll_data, indent=2)
                    st.session_state.tab3_collection_name = coll_data.get(
                        "info", {}).get("name", "Unknown")

                except Exception as e:
                    st.error(f"❌ Lỗi khi đọc file: {str(e)}")

        # Container 2: Run Collection
        if st.session_state.get("tab3_collection_json"):
            with st.container():
                st.markdown("### 2️⃣ Run Collection với Newman")

                col1, col2, col3 = st.columns([2, 1, 1])

                with col1:
                    if st.button("▶️ Chạy Collection", type="primary", use_container_width=True):
                        with st.spinner("Đang chạy Newman (có thể mất vài giây)..."):
                            try:
                                if "tab3_temp_dir" not in st.session_state:
                                    st.session_state.tab3_temp_dir = tempfile.mkdtemp(
                                        prefix="newman_tab3_")

                                tmp_dir = st.session_state.tab3_temp_dir
                                coll_path = os.path.join(
                                    tmp_dir, "uploaded_collection.json")
                                json_rep_path = os.path.join(
                                    tmp_dir, "newman_report.json")
                                html_rep_path = os.path.join(
                                    tmp_dir, "report.html")

                                with open(coll_path, "w", encoding="utf-8") as f:
                                    f.write(
                                        st.session_state.tab3_collection_json)

                                npx_path = r"C:\Program Files\nodejs\npx.cmd"  # chỉnh nếu cần
                                cmd = [
                                    npx_path, "newman", "run", coll_path,
                                    "--reporters", "cli,json,htmlextra",
                                    "--reporter-json-export", json_rep_path,
                                    "--reporter-htmlextra-export", html_rep_path,
                                    "--reporter-htmlextra-logs",
                                    "--reporter-htmlextra-show-request-body",
                                    "--reporter-htmlextra-show-response-body",
                                    "--suppress-exit-code",
                                    "--timeout-request", "60000",
                                ]

                                result = sp.run(cmd, capture_output=True,
                                                text=True, timeout=900)

                                # if result.stdout:
                                #     with st.expander("Newman CLI Output"):
                                #         st.code(result.stdout, "bash")

                                if result.stderr:
                                    with st.expander("Warnings / Errors"):
                                        st.code(result.stderr, "bash")

                                st.info(
                                    f"📂 Thư mục tạm (không tự xóa): **{tmp_dir}**")
                                st.markdown(
                                    f"- Mở thư mục này bằng Explorer để theo dõi trực tiếp các file.")

                                if os.path.exists(html_rep_path):
                                    with open(html_rep_path, "r", encoding="utf-8") as f:
                                        html_content = f.read()
                                    st.session_state.tab3_html_report = html_content

                                    st.markdown(
                                        "### 📊 Báo cáo chi tiết Newman (htmlextra)")
                                    st.components.v1.html(
                                        html_content, height=1000, scrolling=True)

                                    st.success(
                                        f"✅ File report.html đã lưu tại: **{html_rep_path}**")
                                    st.markdown(
                                        f"→ Double-click file **report.html** trong thư mục trên để mở trực tiếp")

                                    # ─── TRÍCH XUẤT ACTUAL RESPONSES (chỉ lấy 'Response Body') ────────
                                    with st.spinner("Tự động trích xuất actual responses (chỉ 'Response Body')..."):
                                        soup = BeautifulSoup(
                                            html_content, 'html.parser')

                                        # tc_index (0-based) → response info
                                        actual_map = {}
                                        actual_items = []
                                        tc_index = 0

                                        for card in soup.find_all('div', class_='card'):
                                            title_tag = card.find(
                                                'h5', class_='card-title')
                                            if not title_tag:
                                                continue

                                            title_text = title_tag.get_text(
                                                strip=True).lower()
                                            if "response body" not in title_text:
                                                continue

                                            code_tag = card.find(
                                                'code', class_='prettyPrint')
                                            if not code_tag:
                                                continue

                                            body_text = code_tag.get_text(
                                                strip=False).strip()
                                            try:
                                                body = json.loads(body_text)
                                            except json.JSONDecodeError:
                                                body = {"raw_text": body_text}

                                            badge = card.find(
                                                'span', class_='badge')
                                            status = 200
                                            if badge:
                                                try:
                                                    status = int(badge.get_text(
                                                        strip=True).strip())
                                                except:
                                                    pass

                                            header = card.find_previous_sibling(
                                                'div', class_='request-name')
                                            req_name = header.get_text(
                                                strip=True) if header else "Unknown"

                                            actual_map[tc_index] = {
                                                "status": status,
                                                "body": json.dumps(body, ensure_ascii=False, indent=2),
                                                "request_name": req_name
                                            }
                                            actual_items.append({
                                                "index": tc_index,
                                                "request_name": req_name,
                                                "status": status,
                                                "response_body": body
                                            })
                                            tc_index += 1

                                        actual_data = {
                                            "collection_name": st.session_state.tab3_collection_name,
                                            "run_time": time.strftime("%Y-%m-%d %H:%M:%S"),
                                            "items": actual_items
                                        }

                                        actual_path = os.path.join(
                                            tmp_dir, "actual_responses.json")
                                        with open(actual_path, "w", encoding="utf-8") as f:
                                            json.dump(actual_data, f, indent=2,
                                                      ensure_ascii=False)

                                        st.session_state.tab3_actual_temp_path = actual_path
                                        st.session_state.tab3_actual_map = actual_map

                                        st.success(
                                            f"✅ Actual responses đã lưu: {actual_path} ({len(actual_map)} response thực tế từ 'Response Body' cards)")

                                else:
                                    st.warning("Không tạo được báo cáo HTML.")

                                st.success("✓ Đã chạy collection xong!")

                            except Exception as e:
                                st.error(
                                    f"Lỗi khi chạy Newman hoặc parse report: {str(e)}")
                                import traceback
                                st.code(traceback.format_exc())

                with col2:
                    if st.button("📊 Xem Report HTML", type="secondary", use_container_width=True,
                                 disabled=not st.session_state.get("tab3_html_report")):
                        if st.session_state.get("tab3_html_report"):
                            st.components.v1.html(
                                st.session_state.tab3_html_report, height=800, scrolling=True)

                with col3:
                    if st.button("🔍 Debug Mapping", type="secondary", use_container_width=True,
                                 disabled=not st.session_state.get("tab3_actual_map")):
                        if "tab3_actual_map" not in st.session_state or not st.session_state.tab3_actual_map:
                            st.warning(
                                "Chưa có actual map. Vui lòng chạy collection trước.")
                        else:
                            with st.spinner("Đang debug mapping..."):
                                actual_map = st.session_state.tab3_actual_map
                                st.subheader("Tổng quan mapping")
                                st.write(
                                    f"→ Tổng response mapped: **{len(actual_map)}**")

                                st.subheader("10 response đầu (index 0-9)")
                                debug_list = []
                                for idx in range(min(10, len(actual_map))):
                                    data = actual_map[idx]
                                    debug_list.append({
                                        "TC Index": idx,
                                        "Request Name": data.get("request_name", "Unknown"),
                                        "Status": data.get("status", "N/A"),
                                        "Body (short)": data.get("body", "")[:200] + "..." if len(data.get("body", "")) > 200 else data.get("body", "")
                                    })
                                debug_df = pd.DataFrame(debug_list)
                                st.dataframe(debug_df)

                # Report display area
                if st.session_state.get("tab3_html_report"):
                    with st.expander("📊 Newman HTML Report", expanded=True):
                        st.components.v1.html(
                            st.session_state.tab3_html_report, height=600, scrolling=True)

        # Container 3: Self-Heal
        if st.session_state.get("tab3_actual_map"):
            with st.container():
                st.markdown("### 3️⃣ Self-Heal Collection")

                heal_info = st.columns(3)
                with heal_info[0]:
                    st.metric("Total Responses", len(
                        st.session_state.tab3_actual_map))
                with heal_info[1]:
                    # Calculate stats
                    actual_map = st.session_state.tab3_actual_map
                    failed = sum(1 for v in actual_map.values()
                                 if v.get("status", 200) >= 400)
                    st.metric("Failed Responses", failed)
                with heal_info[2]:
                    success = len(actual_map) - failed
                    st.metric("Success Responses", success)

                if st.button("🛠️ Auto-Heal Assertions", type="primary", use_container_width=True):
                    if "tab3_actual_map" not in st.session_state:
                        st.error(
                            "Chưa có actual map. Vui lòng chạy collection trước.")
                    else:
                        with st.spinner("Đang self-heal assertion..."):
                            actual_map = st.session_state.tab3_actual_map
                            heal_ctx = {"healed": 0, "kept": 0, "rows": []}
                            healed_coll = json.loads(
                                st.session_state.tab3_collection_json)

                            def process_items(items_list, index_counter=0):
                                for item in items_list:
                                    if "item" in item:
                                        index_counter = process_items(
                                            item["item"], index_counter)
                                        continue

                                    if "request" not in item:
                                        continue

                                    request_name = item.get(
                                        "name", f"Request {index_counter}")

                                    actual = actual_map.get(index_counter, {
                                        "status": "N/A",
                                        "body": "- (Không có response thực tế)"
                                    })

                                    actual_status = actual.get("status", 200)
                                    actual_body = actual.get("body", "{}")
                                    try:
                                        actual_body_json = json.loads(
                                            actual_body)
                                    except:
                                        actual_body_json = {}

                                    need_heal = True  # có thể tinh chỉnh

                                    row = {
                                        "STT": index_counter + 1,
                                        "Name": request_name,
                                        "Actual Status": actual_status,
                                        "Healed": need_heal
                                    }

                                    if not need_heal:
                                        heal_ctx["kept"] += 1
                                        row["Decision"] = "Giữ nguyên"
                                    else:
                                        heal_ctx["healed"] += 1
                                        row["Decision"] = f"Heal → Status {actual_status}"

                                        new_assert = f"""
pm.test("Status code is {actual_status} (auto-healed)", function () {{
    pm.response.to.have.status({actual_status});
}});

pm.test("Response matches actual (auto-healed)", function () {{
    var jsonData = pm.response.json();
    pm.expect(jsonData).to.deep.equal({json.dumps(actual_body_json, ensure_ascii=False)});
}});
"""

                                        events = item.get("event", [])
                                        test_event = next(
                                            (e for e in events if e.get("listen") == "test"), None)

                                        if test_event:
                                            old_exec = "\n".join(
                                                test_event["script"]["exec"])
                                            if "pm.response.to.have.status" not in old_exec:
                                                new_exec = old_exec + "\n\n// Auto-healed\n" + new_assert
                                            else:
                                                new_exec = old_exec
                                        else:
                                            new_exec = new_assert

                                        if not test_event:
                                            events.append({
                                                "listen": "test",
                                                "script": {"type": "text/javascript", "exec": new_exec.split("\n")}
                                            })
                                        else:
                                            test_event["script"]["exec"] = new_exec.split(
                                                "\n")

                                        item["event"] = events

                                    heal_ctx["rows"].append(row)
                                    index_counter += 1

                                return index_counter

                            process_items(healed_coll.get("item", []))

                            healed_json = json.dumps(
                                healed_coll, indent=2, ensure_ascii=False)
                            st.session_state.tab3_healed_collection_json = healed_json

                            st.success(
                                f"Heal hoàn tất:\n• Tổng: {heal_ctx['healed'] + heal_ctx['kept']}\n• Heal: {heal_ctx['healed']}\n• Giữ nguyên: {heal_ctx['kept']}")

                            file_name = f"HEALED_{st.session_state.tab3_collection_name.replace(' ', '_')}_{heal_ctx['healed']}_updated.json"

                            st.download_button(
                                label=f"⬇️ Tải Collection đã heal",
                                data=healed_json,
                                file_name=file_name,
                                mime="application/json",
                                use_container_width=True
                            )

                            with st.expander("Chi tiết heal"):
                                df = pd.DataFrame(heal_ctx["rows"])
                                st.dataframe(df)

                # Download healed collection
                if st.session_state.get("tab3_healed_collection_json"):
                    st.download_button(
                        label="⬇️ Tải Collection đã Heal",
                        data=st.session_state.tab3_healed_collection_json,
                        file_name=f"HEALED_{st.session_state.get('tab3_collection_name', 'collection')}.json",
                        mime="application/json",
                        use_container_width=True
                    )
# ====================== FOOTER ======================
st.markdown("---")
footer_cols = st.columns(3)
with footer_cols[1]:
    st.markdown("""
    <div style="text-align: center; color: #666; font-size: 12px;">
        <p>AUTO GEN TESTCASE</p>
        <p>Sọp Rim</p>
    </div>
    """, unsafe_allow_html=True)
