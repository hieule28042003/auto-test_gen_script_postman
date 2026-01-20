from components.utils import detect_swagger_for_endpoint
import glob
import io
import os
import subprocess as sp
import tempfile
import time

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
from components.utils import merge_schema_and_body, parse_curl_command, parse_headers, flatten_json, parse_body, resolve_ref
from components.generators import (
    generate_postman_collection,
    generate_pre_request_script,
    generate_postman_test,
    generate_advanced_testcases_with_ai,
    generate_postman_test_from_ai_case,
    generate_testcases_from_swagger
)
from components.ui import render_dynamic_config, render_assertion_ui, render_header_config
import sys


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
    "detect_swagger_for_endpoint": None  # Thêm dòng này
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
# ====================== HEADER CHÍNH ======================
# st.title("🚀 API Test Automation Tool")
# st.markdown("""
# <div style="background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); padding: 20px; border-radius: 10px; margin-bottom: 30px;">
#     <h3 style="color: white; margin: 0;">📊 Excel → 🔗 cURL → 🤖 AI Testcases → 🧪 Postman → 📈 Report</h3>
#     <p style="color: white; opacity: 0.9; margin: 5px 0 0 0;">Automated API testing workflow with AI-powered test generation</p>
# </div>
# """, unsafe_allow_html=True)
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
        st.header("🔗 cURL to AI Testcases Generator")

        # Container 1: Nhập cURL
        with st.container():
            st.markdown("### 1️⃣ Nhập cURL Command")
            col1, col2 = st.columns([3, 1])

            with col1:
                curl_input = st.text_area(
                    "Paste cURL command vào đây",
                    height=120,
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
                    keys_to_reset = ["assertions_curl", "selected_status_curl", "curl_response", "curl_response_json",
                                     "response_status_code", "generated_testcases", "last_collection_json"]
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
                                if not body_example and st.session_state.editor.get("body_raw"):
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
                col1, col2, col3, col4 = st.columns(4)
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

                with col4:
                    content_type = response.headers.get(
                        'content-type', 'unknown').split(';')[0]
                    st.metric("Content Type", content_type)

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
        # Container 3.5: Field Intelligence Editor (giữ nguyên giao diện)
        with st.container():
            st.subheader(
                "3.5 Mô tả field cho AI")

            # Toggle để bật/tắt Field Intelligence
            col_toggle, col_info = st.columns([1, 3])
            with col_toggle:
                show_field_intelligence = st.toggle(
                    "Bật Field Intelligence",
                    value=st.session_state.get(
                        "show_field_intelligence", False),
                    help="Bật để nhập mô tả business và rule cho từng field"
                )
                st.session_state.show_field_intelligence = show_field_intelligence

            with col_info:
                if show_field_intelligence:
                    st.info("""
                    **📝 Cách sử dụng Field Intelligence:**
                    1. **Description**: Mô tả business ý nghĩa của field (ví dụ: "Mã khách hàng duy nhất")
                    2. **Mô tả cho AI**: Luật, validate, cho AI (ví dụ: "Chỉ chứa chữ và số, độ dài 6-10 ký tự")
                    
                    **Chỉnh sửa xong, AI sẽ tự dùng khi bạn bấm "Tạo Testcases với AI"**
                    """)

            if show_field_intelligence:
                # Kiểm tra và tạo field_intelligence nếu chưa có
                if not st.session_state.get("field_intelligence") and st.session_state.get("curl_response_json"):
                    with st.spinner("Đang phân tích fields từ response và Swagger..."):
                        # Lấy body từ request
                        body_example = None
                        if st.session_state.editor.get("body_raw"):
                            try:
                                body_example = json.loads(
                                    st.session_state.editor["body_raw"])
                            except:
                                body_example = st.session_state.editor.get(
                                    "body_parsed", {})

                        # Merge schema và body
                        merged_fields = merge_schema_and_body(
                            st.session_state.get("swagger_data"),
                            st.session_state.editor["method"].lower(),
                            st.session_state.editor["url"],
                            body_example
                        )

                        # Thêm cả fields từ response nếu có
                        if st.session_state.get("is_json_response", False):
                            response_fields = flatten_json(
                                st.session_state.curl_response_json)
                            for path, value in response_fields.items():
                                if path not in merged_fields:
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

                                    merged_fields[path] = {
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
                        st.success(
                            f"Đã phân tích được {len(merged_fields)} fields")

                        # Khởi tạo edited_data trong session state
                        st.session_state.field_intelligence_edited = merged_fields.copy()

                # Hiển thị editor
                if st.session_state.get("field_intelligence"):
                    # Tạo DataFrame từ edited data (nếu có), nếu không thì từ gốc
                    if "field_intelligence_edited" not in st.session_state:
                        st.session_state.field_intelligence_edited = st.session_state.field_intelligence.copy()

                    # Chuyển dict thành DataFrame (chuyển enum list thành string)
                    field_list = []
                    for path, data in st.session_state.field_intelligence_edited.items():
                        row = {"Path": path}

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
                        field_df = pd.DataFrame(field_list)

                        # Tạo tabs cho các loại field
                        tab_request, tab_response = st.tabs(
                            ["Các trường trong body", "Các trường trong response"])

                        with tab_request:
                            # Lọc fields từ request (dựa trên path hoặc logic)
                            request_fields = [f for f in field_list
                                              if not f["Path"].startswith("response")
                                              and not f["Path"].startswith("data.")]

                            if request_fields:
                                request_df = pd.DataFrame(request_fields)

                                # Sử dụng một key cố định để tránh reset
                                edited_request_df = st.data_editor(
                                    request_df,
                                    column_config={
                                        "Path": st.column_config.TextColumn("Tên trường", disabled=True),
                                        "type": st.column_config.TextColumn("Kiểu dữ liệu", disabled=True),
                                        "required": st.column_config.CheckboxColumn("Bắt buộc", default=False),
                                        "format": st.column_config.TextColumn("Định dạng"),
                                        "enum": st.column_config.TextColumn("Tập hợp các giá trị cho phép"),
                                        "min": st.column_config.NumberColumn("Min"),
                                        "max": st.column_config.NumberColumn("Max"),
                                        "example": st.column_config.TextColumn("Ví dụ"),
                                        "description": st.column_config.TextColumn(
                                            "Mô tả ý nghĩa",
                                            help="Mô tả ý nghĩa business của field"
                                        ),
                                        "ai_hint": st.column_config.TextColumn(
                                            "Mô tả cho AI",
                                            help="Rule, constraint, validation cho AI"
                                        )
                                    },
                                    column_order=["Path", "type", "required", "format", "enum",
                                                  "min", "max", "example", "description", "ai_hint"],
                                    num_rows="fixed",
                                    use_container_width=True,
                                    hide_index=True,
                                    key="request_fields_editor_fixed"  # Key cố định
                                )

                                # Nút để lưu thay đổi (chỉ khi người dùng muốn)
                                col_save, col_reset = st.columns(2)
                                with col_save:
                                    if st.button("💾 Lưu thay đổi Request Fields", type="secondary", use_container_width=True):
                                        # Cập nhật session state khi người dùng bấm lưu
                                        for _, row in edited_request_df.iterrows():
                                            path = row["Path"]
                                            if path in st.session_state.field_intelligence_edited:
                                                # Parse enum từ string về list
                                                enum_str = str(row["enum"]) if pd.notna(
                                                    row["enum"]) else ""
                                                enum_list = [
                                                    e.strip() for e in enum_str.split(",") if e.strip()]

                                                st.session_state.field_intelligence_edited[path].update({
                                                    "required": bool(row["required"]),
                                                    "format": str(row["format"]) if pd.notna(row["format"]) else "",
                                                    "enum": enum_list,
                                                    "min": row["min"] if pd.notna(row["min"]) else None,
                                                    "max": row["max"] if pd.notna(row["max"]) else None,
                                                    "description": str(row["description"]) if pd.notna(row["description"]) else "",
                                                    "ai_hint": str(row["ai_hint"]) if pd.notna(row["ai_hint"]) else ""
                                                })
                                        st.success(
                                            "✅ Đã lưu thay đổi request fields")
                                        st.rerun()

                                with col_reset:
                                    if st.button("↩️ Hoàn tác Request Fields", type="secondary", use_container_width=True):
                                        # Reset về giá trị gốc
                                        st.session_state.field_intelligence_edited = st.session_state.field_intelligence.copy()
                                        st.success(
                                            "✅ Đã hoàn tác về giá trị gốc")
                                        st.rerun()

                                st.caption(
                                    "💡 Chỉnh sửa xong, bấm 'Lưu thay đổi' để lưu. AI sẽ dùng khi bạn gen testcase.")
                            else:
                                st.info(
                                    "Chưa có request fields. Hãy send request với body để phân tích.")

                        with tab_response:
                            # Lọc fields từ response
                            response_fields = [f for f in field_list
                                               if f["Path"].startswith(("response", "data.", "result.", "items."))]

                            if response_fields:
                                response_df = pd.DataFrame(response_fields)

                                edited_response_df = st.data_editor(
                                    response_df,
                                    column_config={
                                        "Path": st.column_config.TextColumn("Field Path", disabled=True),
                                        "type": st.column_config.TextColumn("Type", disabled=True),
                                        "example": st.column_config.TextColumn("Example Value", disabled=True),
                                        "description": st.column_config.TextColumn(
                                            "Response Field Meaning",
                                            help="Ý nghĩa của field trong response"
                                        ),
                                        "ai_hint": st.column_config.TextColumn(
                                            "AI Validation Rule",
                                            help="Rule để validate response field"
                                        )
                                    },
                                    column_order=[
                                        "Path", "type", "example", "description", "ai_hint"],
                                    num_rows="fixed",
                                    use_container_width=True,
                                    hide_index=True,
                                    key="response_fields_editor_fixed"  # Key cố định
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
                                        st.rerun()

                                with col_reset2:
                                    if st.button("↩️ Hoàn tác Response Fields", type="secondary", use_container_width=True):
                                        # Reset về giá trị gốc
                                        st.session_state.field_intelligence_edited = st.session_state.field_intelligence.copy()
                                        st.success(
                                            "✅ Đã hoàn tác về giá trị gốc")
                                        st.rerun()
                            else:
                                st.info(
                                    "Chưa có response fields. Hãy send request để nhận response.")

                        # Nút reset tất cả (giữ lại)
                        if st.button("🔄 Reset tất cả về mặc định", type="secondary", use_container_width=True):
                            st.session_state.field_intelligence = {}
                            st.session_state.field_intelligence_edited = {}
                            st.rerun()

                        st.caption(
                            f"📊 Tổng: {len(field_list)} fields | Chỉnh sửa → Lưu → AI sẽ dùng khi gen testcase")

                    else:
                        st.info(
                            "Chưa có field intelligence. Hãy send request trước.")
                else:
                    st.info("Bật toggle và send request để phân tích fields.")

                # Phần upload field config (tùy chọn)
                uploaded_field_config = st.file_uploader(
                    "📁 Upload Field Intelligence Config (JSON) - Tùy chọn",
                    type=["json"],
                    help="Upload file config field intelligence đã lưu trước đó",
                    key="field_config_uploader"
                )

                if uploaded_field_config:
                    try:
                        field_config = json.loads(uploaded_field_config.read())
                        if "fields" in field_config:
                            st.session_state.field_intelligence = field_config["fields"]
                            st.session_state.field_intelligence_edited = field_config["fields"].copy(
                            )
                            st.success(
                                f"Đã load {len(field_config['fields'])} fields từ config file")
                            st.rerun()
                    except Exception as e:
                        st.error(f"Lỗi khi đọc file config: {e}")
                st.markdown("---")
        # Container 4: AI Testcase Generation
        with st.container():
            st.markdown("### 4️⃣ AI Testcase Generation")

            # Swagger detection info
            if st.session_state.get("swagger_data"):
                st.success(
                    f"🟢 **Swagger detected:** {st.session_state.get('swagger_file', 'Unknown')}")
            else:
                st.info(
                    "🔵 Không có Swagger → AI sinh dựa trên request/response thực tế")

            # Generation options
            col_gen, col_config = st.columns([2, 1])

            with col_gen:
                st.markdown("#### Chọn chiến lược sinh testcase")
                gen_option = st.radio(
                    "Chọn chiến lược sinh testcase:",
                    [
                        "Batch 1: Positive + Validation cơ bản (Nhanh nhất)",
                        "Toàn bộ: Bao quát đầy đủ các trường hợp",
                        "Tùy chỉnh số lượng"
                    ],
                    index=1
                )

                if "Tùy chỉnh" in gen_option:
                    target_total = st.slider(
                        "Số testcase muốn sinh", 10, 100, 25, 5)
                else:
                    target_total = st.session_state.get("suggested_total", 25)

                # Tìm phần code này trong Container 4 (AI Testcase Generation):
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

                    # TỰ ĐỘNG xây dựng field spec từ field_intelligence_edited
                    field_spec_str = ""
                    if "field_intelligence_edited" in st.session_state and st.session_state.field_intelligence_edited:
                        # Chỉ lấy request fields (bỏ response fields)
                        request_fields = {}
                        for path, data in st.session_state.field_intelligence_edited.items():
                            if not any(prefix in path.lower() for prefix in ["response", "data.", "result.", "items.", "error"]):
                                request_fields[path] = data

                        if request_fields:
                            field_spec_str = "=== FIELD INTELLIGENCE (từ phần 3.5) ===\n"
                            field_spec_str += "Các fields từ request body và thông tin chi tiết:\n\n"

                            for path, data in request_fields.items():
                                field_spec_str += f"• {path}:\n"
                                field_spec_str += f"  Type: {data.get('type', 'unknown')}\n"
                                field_spec_str += f"  Required: {'YES' if data.get('required', False) else 'NO'}\n"
                                if data.get('format'):
                                    field_spec_str += f"  Format: {data['format']}\n"
                                if data.get('enum'):
                                    field_spec_str += f"  Enum: {data['enum']}\n"
                                if data.get('min') is not None:
                                    field_spec_str += f"  Min: {data['min']}\n"
                                if data.get('max') is not None:
                                    field_spec_str += f"  Max: {data['max']}\n"
                                if data.get('example'):
                                    field_spec_str += f"  Example: {data['example']}\n"
                                if data.get('description'):
                                    field_spec_str += f"  Description: {data['description']}\n"
                                if data.get('ai_hint'):
                                    field_spec_str += f"  AI Hint: {data['ai_hint']}\n"
                                field_spec_str += "\n"

                            field_spec_str += "Rules từ Field Intelligence:\n"
                            field_spec_str += "- REQUIRED fields must always exist in positive cases\n"
                            field_spec_str += "- Respect data type, format, enum, min, max constraints\n"
                            field_spec_str += "- Negative cases must violate exactly ONE constraint at a time\n"
                            field_spec_str += "- Follow business rules from 'Description' and 'AI Hint'\n"
                            field_spec_str += "=== END FIELD INTELLIGENCE ===\n\n"

                            st.info(
                                f"✅ AI sẽ dùng {len(request_fields)} fields từ Field Intelligence (đã chỉnh sửa)")

                    # Phần còn lại giữ nguyên
                    if "Batch 1" in gen_option:
                        batches = [
                            (min(25, target_total), "Positive cases + Validation cơ bản + Missing required fields")]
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

                    all_testcases = []
                    for batch_idx, (batch_size, focus) in enumerate(batches):
                        st.markdown(
                            f"### Đang sinh batch {batch_idx + 1}/{len(batches)} — {focus} (~{batch_size} case)")

                        # Thêm vào enhanced_prompt
                        enhanced_prompt = f"""
                Bạn là chuyên gia QA API chuyên nghiệp. Hãy sinh testcase chất lượng cực cao cho endpoint sau:
                Endpoint: {request_info['method'].upper()} {request_info['url']}
                Request mẫu: {json.dumps(request_info.get('body_parsed') or {}, ensure_ascii=False, indent=2)}
                Response mẫu (status {response_info['status_code']}): {json.dumps(response_info['response_json'], ensure_ascii=False, indent=2)}
                Tập trung batch này vào: {focus}
                Ưu tiên cao cho các validation thực tế:
                - code: không trùng, không rỗng, không ký tự đặc biệt
                - name: không rỗng, không chỉ khoảng trắng
                - percentage/amount/outPriceTax: không âm, hợp lý
                - vatRate/statusSale: giá trị hợp lệ (theo business)
                - description: có/không có đều được

                {field_spec_str}  # <--- Phần Field Intelligence

                Sinh đúng {batch_size} testcase với format JSON array, mỗi testcase có:
                - name: ngắn gọn, rõ ràng
                - description: chi tiết mục đích
                - type: Positive / Negative / Validation / Edge / Security
                - expected_status: mã HTTP chính xác
                - modified_request: chỉ ghi đè field thay đổi (body và headers)
                - expected_body: nếu có error message cụ thể (ví dụ "SURCHARGE_DUPLICATE_CODE")
                Hãy sinh case đa dạng, sáng tạo nhưng thực tế!
                """

                        with st.spinner(f"Đang gọi AI sinh batch {batch_idx + 1}..."):
                            # Gọi AI với field_intelligence
                            batch_testcases = generate_advanced_testcases_with_ai(
                                request_info=request_info,
                                response_info=response_info,
                                api_key=api_key,
                                model=model,
                                extra_prompt=enhanced_prompt,
                                field_intelligence=request_fields if 'request_fields' in locals(
                                ) and request_fields else None
                            )
                            if batch_testcases and isinstance(batch_testcases, list):
                                all_testcases.extend(batch_testcases)
                                st.success(
                                    f"✅ Batch {batch_idx + 1}: Sinh được {len(batch_testcases)} testcase")
                            else:
                                st.error(
                                    f"Batch {batch_idx + 1} không sinh được testcase nào")

                    if all_testcases:
                        st.session_state.generated_testcases = all_testcases
                        st.success(
                            f"🎉 HOÀN TẤT! Tổng cộng sinh được **{len(all_testcases)} testcase** chất lượng cao, bao quát đầy đủ!")
                        st.balloons()
                    else:
                        st.error(
                            "Không sinh được testcase nào từ tất cả batch.")

                    with col_config:
                        st.selectbox(
                            "Model AI đã chọn",
                            ["Gemini 2.5 Pro (Ổn định)", "Grok (xAI)", "Gemini 3 Pro Preview",
                                "Gemini 3 Flash Preview", "GPT-4o"],
                            key="ai_model_display",
                            disabled=True
                        )
            # st.caption(
            #     f"Selected: {st.session_state.get('ai_model_select', 'Gemini 2.5 Pro')}")
        st.markdown("---")
        # Container 5: Generated Testcases List
        if "generated_testcases" in st.session_state and st.session_state.generated_testcases:
            with st.container():
                st.subheader(
                    f"Generated Testcases ({len(st.session_state.generated_testcases)} cases)")

                # Thống kê loại testcase (không icon)
                type_counts = {}
                for tc in st.session_state.generated_testcases:
                    t = tc.get("type", "Other")
                    type_counts[t] = type_counts.get(t, 0) + 1

                if type_counts:
                    cols = st.columns(len(type_counts))
                    for col, (t, cnt) in zip(cols, type_counts.items()):
                        with col:
                            st.metric(t.capitalize(), cnt)

                st.markdown("---")

                # Danh sách testcase
                for idx, tc in enumerate(st.session_state.generated_testcases, start=1):
                    # Lấy và làm sạch tên
                    original_name = tc.get('name', f"Testcase {idx}").strip()
                    cleaned_name = original_name

                    # Loại bỏ tiền tố TCxx_ hoặc Testcase xx_ cũ nếu có
                    if '_' in original_name:
                        parts = original_name.split('_', 1)
                        if len(parts) > 1:
                            prefix = parts[0].lower()
                            if (prefix.startswith('tc') and prefix[2:].isdigit()) or \
                                    (prefix.startswith('testcase') and prefix[8:].isdigit()):
                                cleaned_name = parts[1].strip()

                    # Đánh số lại theo thứ tự toàn cục
                    tc_name = f"TC{idx:02d}_{cleaned_name}"

                    tc_type = tc.get('type', 'Unknown')

                    with st.expander(tc_name, expanded=False):
                        col1, col2 = st.columns([1, 2])
                        with col1:
                            st.write(f"**Type:** {tc_type}")
                            st.write(
                                f"**Expected Status:** {tc.get('expected_status', 200)}")

                        with col2:
                            if tc.get("modified_request"):
                                st.markdown("**Modified Request**")
                                st.json(tc["modified_request"], expanded=False)

                            if tc.get("expected_body"):
                                st.markdown("**Expected Body**")
                                st.json(tc["expected_body"], expanded=False)

                # Action buttons
                col1, col2 = st.columns(2)
                with col1:
                    if st.button("Tạo Postman Collection", type="primary", use_container_width=True):
                        with st.spinner("Đang tạo Postman Collection..."):
                            collection = generate_postman_collection(
                                testcases=st.session_state.generated_testcases,
                                base_method=st.session_state.editor["method"],
                                base_url=st.session_state.editor["url"],
                                base_headers=st.session_state.editor["headers"],
                                response_sample=st.session_state.curl_response_json,
                                request_body_sample=st.session_state.editor.get(
                                    "body_raw", {})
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
                            st.download_button(
                                label=f"⬇️ Tải Expected Responses JSON ({len(st.session_state.generated_testcases)} items)",
                                data=expected_json,
                                file_name=expected_filename,
                                mime="application/json",
                                use_container_width=True
                            )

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

                with col2:
                    if st.button("Tải Testcase Excel Vip Pro", type="secondary", use_container_width=True):
                        with st.spinner("Đang tạo báo cáo testcase chuyên nghiệp..."):
                            wb = Workbook()
                            ws_cover = wb.active
                            ws_cover.title = "Cover"

                            # ─── SHEET COVER ────────────────────────────────────────
                            title_font = Font(name='Calibri', size=20,
                                              bold=True, color="1F4E78")
                            subtitle_font = Font(
                                name='Calibri', size=14, bold=True)
                            normal_font = Font(name='Calibri', size=11)

                            ws_cover['A2'] = "BÁO CÁO TESTCASE TỰ ĐỘNG"
                            ws_cover['A2'].font = title_font
                            ws_cover.merge_cells('A2:F2')
                            ws_cover['A2'].alignment = Alignment(
                                horizontal="center", vertical="center")

                            ws_cover['A4'] = "API Endpoint:"
                            ws_cover['B4'] = f"{st.session_state.editor['method']} {st.session_state.editor['url']}"
                            ws_cover['A4'].font = subtitle_font
                            ws_cover['B4'].font = normal_font

                            ws_cover['A5'] = "Ngày tạo:"
                            ws_cover['B5'] = datetime.now().strftime(
                                "%d/%m/%Y %H:%M")
                            ws_cover['A6'] = "Người tạo:"
                            ws_cover['B6'] = "Phạm Minh Đức"
                            ws_cover['A7'] = "Số lượng testcase:"
                            ws_cover['B7'] = len(
                                st.session_state.generated_testcases)

                            for row in range(4, 8):
                                ws_cover[f'A{row}'].font = subtitle_font
                                ws_cover[f'B{row}'].font = normal_font

                            ws_cover.column_dimensions['A'].width = 20
                            ws_cover.column_dimensions['B'].width = 60

                            # ─── SHEET SUMMARY ──────────────────────────────────────
                            ws_summary = wb.create_sheet("Summary", 1)

                            ws_summary['A1'] = "THỐNG KÊ TESTCASE"
                            ws_summary['A1'].font = Font(
                                bold=True, size=16, color="1F4E78")
                            ws_summary.merge_cells('A1:D1')
                            ws_summary['A1'].alignment = Alignment(
                                horizontal="center")

                            headers_summary = ["Loại Testcase",
                                               "Số lượng", "Tỷ lệ (%)", "Mô tả ngắn"]
                            for col, h in enumerate(headers_summary, 1):
                                cell = ws_summary.cell(3, col, h)
                                cell.font = Font(bold=True)
                                cell.fill = PatternFill(
                                    "solid", start_color="D9EAD3")
                                cell.alignment = Alignment(horizontal="center")

                            type_counts = {"Positive": 0, "Negative": 0,
                                           "Validation": 0, "Edge": 0, "Security": 0, "Other": 0}
                            for tc in st.session_state.generated_testcases:
                                t = tc.get("type", "Other")
                                type_counts[t] = type_counts.get(t, 0) + 1

                            total = len(st.session_state.generated_testcases)
                            row = 4
                            for t, cnt in type_counts.items():
                                if cnt == 0:
                                    continue
                                ws_summary[f'A{row}'] = t
                                ws_summary[f'B{row}'] = cnt
                                ws_summary[f'C{row}'] = f"{cnt / total * 100:.1f}%" if total > 0 else "0%"
                                ws_summary[f'D{row}'] = {
                                    "Positive": "Trường hợp thành công bình thường",
                                    "Negative": "Trường hợp lỗi dự kiến (4xx)",
                                    "Validation": "Kiểm tra validate input",
                                    "Edge": "Giá trị biên, max/min",
                                    "Security": "Kiểm tra bảo mật",
                                    "Other": "Các case khác"
                                }.get(t, "")
                                row += 1

                            # Format bảng Summary
                            tab = Table(displayName="SummaryTable",
                                        ref=f"A3:D{row-1}")
                            style = TableStyleInfo(name="TableStyleMedium9", showFirstColumn=False,
                                                   showLastColumn=False, showRowStripes=True, showColumnStripes=False)
                            tab.tableStyleInfo = style
                            ws_summary.add_table(tab)

                            ws_summary.column_dimensions['A'].width = 18
                            ws_summary.column_dimensions['B'].width = 12
                            ws_summary.column_dimensions['C'].width = 12
                            ws_summary.column_dimensions['D'].width = 45

                            # ─── SHEET TESTCASES ────────────────────────────────────
                            ws_tc = wb.create_sheet("Testcases", 2)

                            headers = [
                                "STT", "ID TC", "Tên Testcase", "Loại", "Priority", "Mô tả",
                                "Method", "Endpoint", "Headers", "Body", "Expected Status", "Expected Body"
                            ]

                            # Header style
                            header_fill = PatternFill(
                                start_color="4F81BD", end_color="4F81BD", fill_type="solid")
                            header_font = Font(bold=True, color="FFFFFF")

                            for col_num, header in enumerate(headers, 1):
                                cell = ws_tc.cell(1, col_num, header)
                                cell.fill = header_fill
                                cell.font = header_font
                                cell.alignment = Alignment(
                                    horizontal="center", vertical="center", wrap_text=True)
                                cell.border = Border(left=Side(style='thin'), right=Side(style='thin'),
                                                     top=Side(style='thin'), bottom=Side(style='thin'))

                            # Dữ liệu
                            priority_map = {
                                "Positive": "Medium", "Negative": "High", "Validation": "High",
                                "Edge": "Medium", "Security": "Critical", "Other": "Low"
                            }

                            for i, tc in enumerate(st.session_state.generated_testcases):
                                mod_req = tc.get("modified_request") or {}
                                body = mod_req.get("body", {}) if isinstance(
                                    mod_req, dict) else {}
                                headers_mod = mod_req.get(
                                    "headers", {}) if isinstance(mod_req, dict) else {}

                                tc_type = tc.get("type", "Other")
                                priority = priority_map.get(tc_type, "Low")

                                row_data = [
                                    i + 1,
                                    f"AI-{i+1:03d}",
                                    tc.get("name", "N/A"),
                                    tc_type,
                                    priority,
                                    tc.get("description", ""),
                                    st.session_state.editor["method"],
                                    st.session_state.editor["url"],
                                    json.dumps(headers_mod, ensure_ascii=False,
                                               indent=2) if headers_mod else "-",
                                    json.dumps(body, ensure_ascii=False,
                                               indent=2) if body else "-",
                                    tc.get("expected_status", 200),
                                    json.dumps(tc.get("expected_body", {}),
                                               ensure_ascii=False, indent=2)
                                ]

                                for col_idx, value in enumerate(row_data, 1):
                                    cell = ws_tc.cell(i + 2, col_idx, value)
                                    cell.alignment = Alignment(
                                        wrap_text=True, vertical="top")
                                    cell.border = Border(left=Side(style='thin'), right=Side(style='thin'),
                                                         top=Side(style='thin'), bottom=Side(style='thin'))

                                    # Màu nền theo loại
                                    if tc_type == "Positive":
                                        cell.fill = PatternFill(
                                            start_color="E2F0D9", fill_type="solid")
                                    elif tc_type in ["Negative", "Validation"]:
                                        cell.fill = PatternFill(
                                            start_color="FCE4D6", fill_type="solid")
                                    elif tc_type == "Security":
                                        cell.fill = PatternFill(
                                            start_color="FFD966", fill_type="solid")

                                    # Màu Expected Status
                                    if col_idx == 11:
                                        if value == 200:
                                            cell.fill = PatternFill(
                                                "solid", start_color="C6EFCE")
                                        elif 400 <= value < 500:
                                            cell.fill = PatternFill(
                                                "solid", start_color="FFC7CE")
                                        else:
                                            cell.fill = PatternFill(
                                                "solid", start_color="FFD966")

                            # Tự động width + freeze
                            col_widths = [6, 10, 25, 12, 10,
                                          45, 8, 50, 30, 50, 12, 50]
                            for col, width in enumerate(col_widths, 1):
                                ws_tc.column_dimensions[get_column_letter(
                                    col)].width = width

                            ws_tc.freeze_panes = "A2"

                            # Thêm Table style cho dễ filter
                            tab_ref = f"A1:L{len(st.session_state.generated_testcases)+1}"
                            tab_tc = Table(
                                displayName="TestcasesTable", ref=tab_ref)
                            tab_tc.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showFirstColumn=False,
                                                                   showLastColumn=False, showRowStripes=True, showColumnStripes=False)
                            ws_tc.add_table(tab_tc)

                            # ─── LƯU FILE ───────────────────────────────────────────
                            excel_buffer = io.BytesIO()
                            wb.save(excel_buffer)
                            excel_buffer.seek(0)

                            st.download_button(
                                label="⬇️ Tải Báo cáo Testcase Chuyên nghiệp (.xlsx)",
                                data=excel_buffer,
                                file_name=f"Testcase_Report_AI_{st.session_state.editor['method']}_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx",
                                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                use_container_width=True
                            )

                        st.success(
                            "Đã tạo báo cáo chuyên nghiệp! File có trang bìa, summary, bảng filter, màu sắc phân loại rõ ràng.")
        st.markdown("---")
        # Container 6: Run Collection & Self-Heal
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

                            npx_path = r"C:\Program Files\nodejs\npx.cmd"  # Chỉnh lại nếu cần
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

                            if result.stderr:
                                with st.expander("⚠️ Newman Warnings/Errors", expanded=bool(result.stderr)):
                                    st.code(result.stderr, language="bash")

                            if os.path.exists(json_report_path):
                                with open(json_report_path, "r", encoding="utf-8") as f:
                                    report = json.load(f)
                                st.session_state.newman_report = report
                                st.session_state.tab2_json_report_path = json_report_path

                            if os.path.exists(html_report_path):
                                with open(html_report_path, "r", encoding="utf-8") as f:
                                    html_content = f.read()
                                st.session_state.html_report_content = html_content
                                st.session_state.tab2_html_report_path = html_report_path

                                # CSS ép full-width cực mạnh (override mọi container)
                                st.markdown(
                                    """
                                    <style>
                                        /* Ép toàn bộ trang bỏ giới hạn width */
                                        .stApp > div:first-child > div > div > div {
                                            max-width: 100% !important;
                                            width: 100% !important;
                                            padding-left: 0 !important;
                                            padding-right: 0 !important;
                                        }
                                        
                                        /* Ép block-container full màn hình */
                                        .main .block-container {
                                            max-width: 100vw !important;
                                            width: 100vw !important;
                                            padding: 1rem 0 !important;
                                            margin: 0 !important;
                                        }
                                        
                                        /* Ép iframe full 100% */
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
                                        
                                        /* Giảm margin tiêu đề */
                                        h3, h4 {
                                            margin: 0.5rem 0 0.25rem 0 !important;
                                            padding-left: 1rem;
                                        }
                                        
                                        /* Ẩn sidebar nếu cần full màn (tùy chọn) */
                                        section[data-testid="stSidebar"] {
                                            display: none !important;
                                        }
                                    </style>
                                    """,
                                    unsafe_allow_html=True
                                )

                                # Tiêu đề
                                st.markdown(
                                    "### Báo cáo chi tiết Newman")

                                # Nhúng báo cáo full-width
                                st.components.v1.html(
                                    html_content,
                                    height=1400,  # Tăng để hiển thị nhiều nội dung hơn
                                    scrolling=True
                                )

                                # Thông báo file (gọn gàng)
                                st.caption(
                                    f"Thư mục tạm: {tmp_dir} | File report.html: {html_report_path}")
                                # st.markdown(
                                #     f"→ Double-click file **report.html** trong thư mục trên để mở trực tiếp")

                                # ─── TRÍCH XUẤT DỮ LIỆU CHI TIẾT TỪ CẢ JSON VÀ HTML REPORT ────────
                                with st.spinner("Tự động trích xuất dữ liệu chi tiết từ cả JSON và HTML report..."):
                                    try:
                                        # Thêm import DataValidation ở đầu file nếu chưa có
                                        # from openpyxl.worksheet.datavalidation import DataValidation

                                        request_details = []

                                        # 1. Parse JSON report để lấy thông tin chính xác
                                        if os.path.exists(json_report_path):
                                            with open(json_report_path, 'r', encoding='utf-8') as f:
                                                json_report = json.load(f)

                                            if 'run' in json_report and 'executions' in json_report['run']:
                                                executions = json_report['run']['executions']

                                                # 2. Parse HTML để lấy body và headers
                                                soup = BeautifulSoup(
                                                    html_content, 'html.parser')

                                                # Tìm tất cả các response body trong HTML
                                                html_response_bodies = []
                                                html_request_bodies = []
                                                html_request_headers_list = []

                                                # Tìm tất cả các code tag với class prettyPrint
                                                code_tags = soup.find_all(
                                                    'code', class_='prettyPrint')

                                                for code_tag in code_tags:
                                                    # Tìm parent để xác định loại (request body, response body, headers)
                                                    parent = code_tag.find_parent(
                                                        'div', class_='card-body')
                                                    if parent:
                                                        # Tìm title để xác định loại
                                                        title_tag = parent.find(
                                                            'h5', class_='card-title')
                                                        if title_tag:
                                                            title_text = title_tag.get_text(
                                                                strip=True).lower()
                                                            body_text = code_tag.get_text(
                                                                strip=False).strip()

                                                            if "response body" in title_text:
                                                                html_response_bodies.append(
                                                                    body_text)
                                                            elif "request body" in title_text:
                                                                html_request_bodies.append(
                                                                    body_text)

                                                # Tìm tất cả các request headers trong HTML
                                                header_sections = soup.find_all(
                                                    'h5', string=lambda text: text and 'request headers' in text.lower())
                                                for header_section in header_sections:
                                                    parent_div = header_section.find_parent(
                                                        'div', class_='card-body')
                                                    if parent_div:
                                                        headers_dict = {}
                                                        table = parent_div.find(
                                                            'table')
                                                        if table:
                                                            rows = table.find_all(
                                                                'tr')
                                                            for row in rows:
                                                                cols = row.find_all(
                                                                    'td')
                                                                if len(cols) >= 2:
                                                                    header_name = cols[0].get_text(
                                                                        strip=True)
                                                                    header_value = cols[1].get_text(
                                                                        strip=True)
                                                                    if header_name:
                                                                        headers_dict[header_name] = header_value

                                                        html_request_headers_list.append(
                                                            headers_dict)

                                                # Debug: hiển thị số lượng tìm được
                                                st.info(
                                                    f"Tìm thấy: {len(html_response_bodies)} response body, {len(html_request_bodies)} request body, {len(html_request_headers_list)} headers section")

                                                # 3. MAP dữ liệu từ JSON với HTML theo thứ tự
                                                for idx, execution in enumerate(executions):
                                                    item = execution.get(
                                                        'item', {})
                                                    request_info = execution.get(
                                                        'request', {})
                                                    response_info = execution.get(
                                                        'response', {})

                                                    # Lấy description/mô tả từ JSON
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

                                                    # Lấy body từ HTML theo thứ tự
                                                    request_body = "{}"
                                                    response_body = "{}"
                                                    request_headers = {}

                                                    # Lấy request body từ HTML (theo index)
                                                    if idx < len(html_request_bodies):
                                                        try:
                                                            body_json = json.loads(
                                                                html_request_bodies[idx])
                                                            request_body = json.dumps(
                                                                body_json, ensure_ascii=False, indent=2)
                                                        except:
                                                            request_body = html_request_bodies[idx]

                                                    # Lấy response body từ HTML (theo index)
                                                    if idx < len(html_response_bodies):
                                                        try:
                                                            body_json = json.loads(
                                                                html_response_bodies[idx])
                                                            response_body = json.dumps(
                                                                body_json, ensure_ascii=False, indent=2)
                                                        except:
                                                            response_body = html_response_bodies[idx]

                                                    # Lấy headers từ HTML (theo index)
                                                    if idx < len(html_request_headers_list):
                                                        request_headers = html_request_headers_list[idx]

                                                    # Nếu không có headers từ HTML, thử lấy từ JSON
                                                    if not request_headers and 'headers' in request_info:
                                                        headers_dict = {}
                                                        json_headers = request_info['headers']
                                                        if isinstance(json_headers, list):
                                                            for header in json_headers:
                                                                if isinstance(header, dict) and 'key' in header and 'value' in header:
                                                                    headers_dict[header['key']
                                                                                 ] = header['value']
                                                        request_headers = headers_dict

                                                    # Tạo record với mô tả
                                                    req_detail = {
                                                        "index": idx,
                                                        "mo_ta": description,
                                                        "actual_status": actual_status,
                                                        "request_headers": json.dumps(request_headers, ensure_ascii=False, indent=2) if request_headers else "{}",
                                                        "request_body": request_body,
                                                        "response_body": response_body
                                                    }

                                                    request_details.append(
                                                        req_detail)

                                    except Exception as e:
                                        st.error(
                                            f"Lỗi khi parse report: {str(e)}")
                                        import traceback
                                        st.code(traceback.format_exc())
                                    else:
                                        st.warning(
                                            "Không tìm thấy JSON report")

                                # Lưu vào session state
                                st.session_state.tab2_request_details = request_details

                                if request_details:
                                    st.success(
                                        f"✅ Đã map thành công **{len(request_details)}** request")

                                    # Hiển thị preview chi tiết hơn
                                    st.markdown(
                                        "### 👁️ Preview dữ liệu đã map")
                                    preview_data = []
                                    for i, req in enumerate(request_details[:5]):
                                        status_display = req["actual_status"]
                                        if status_display == 0:
                                            status_display = "N/A"

                                        has_request_body = req["request_body"] not in [
                                            "{}", ""]
                                        has_response_body = req["response_body"] not in [
                                            "{}", ""]
                                        has_headers = req["request_headers"] not in [
                                            "{}", ""]

                                        preview_data.append({
                                            "STT": i + 1,
                                            "Mô tả": req["mo_ta"][:50] + "..." if len(req["mo_ta"]) > 50 else req["mo_ta"],
                                            "Status": status_display,
                                            "Headers": "✅" if has_headers else "❌",
                                            "Request Body": "✅" if has_request_body else "❌",
                                            "Response Body": "✅" if has_response_body else "❌"
                                        })

                                    if preview_data:
                                        df_preview = pd.DataFrame(preview_data)
                                        st.dataframe(df_preview)

                                        # Hiển thị chi tiết request đầu tiên
                                #         if request_details:
                                #             first_req = request_details[0]
                                #             with st.expander("📋 Chi tiết Request đầu tiên", expanded=True):
                                #                 col1, col2 = st.columns(2)
                                #                 with col1:
                                #                     st.markdown(
                                #                         f"**Mô tả:** {first_req['mo_ta']}")
                                #                 with col2:
                                #                     st.metric(
                                #                         "Status", first_req["actual_status"])

                                #                 st.markdown(
                                #                     "#### Request Headers")
                                #                 if first_req["request_headers"] not in ["{}", ""]:
                                #                     try:
                                #                         headers_json = json.loads(
                                #                             first_req["request_headers"])
                                #                         st.json(headers_json)
                                #                     except:
                                #                         st.code(
                                #                             first_req["request_headers"])
                                #                 else:
                                #                     st.info("Không có headers")

                                #                 st.markdown(
                                #                     "#### Request Body")
                                #                 if first_req["request_body"] not in ["{}", ""]:
                                #                     try:
                                #                         body_json = json.loads(
                                #                             first_req["request_body"])
                                #                         st.json(body_json)
                                #                     except:
                                #                         st.code(
                                #                             first_req["request_body"])
                                #                 else:
                                #                     st.info(
                                #                         "Không có request body")

                                #                 st.markdown(
                                #                     "#### Response Body")
                                #                 if first_req["response_body"] not in ["{}", ""]:
                                #                     try:
                                #                         resp_json = json.loads(
                                #                             first_req["response_body"])
                                #                         st.json(resp_json)
                                #                     except:
                                #                         st.code(
                                #                             first_req["response_body"])
                                #                 else:
                                #                     st.info(
                                #                         "Không có response body")
                                # else:
                                #     st.warning("⚠️ Không map được request nào")

                                # ─── TẠO EXCEL BÁO CÁO CHUYÊN NGHIỆP ────────
                                with st.spinner("Tạo file Excel báo cáo chuyên nghiệp..."):
                                    try:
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
                                            "STT", "Mô tả Testcase", "Actual Status",
                                            "Kết quả", "Tester Review",
                                            "Request Headers", "Request Body", "Response Body"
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
                                        # THÊM IMPORT NÀY Ở ĐẦU FILE NẾU CHƯA CÓ:
                                        # from openpyxl.worksheet.datavalidation import DataValidation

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

                                            row_data = [
                                                i + 1,
                                                req.get(
                                                    "mo_ta", f"Testcase {i+1}"),
                                                actual_status if actual_status != 0 else "N/A",
                                                auto_result,
                                                "",
                                                req.get(
                                                    "request_headers", "{}"),
                                                req.get("request_body", "{}"),
                                                req.get("response_body", "{}")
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

                                        # ==================== LƯU FILE ====================
                                        excel_buffer = io.BytesIO()
                                        wb.save(excel_buffer)
                                        excel_buffer.seek(0)

                                        st.session_state.tab2_excel_buffer = excel_buffer.read()
                                        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                                        endpoint_name = urlparse(st.session_state.editor["url"]).path.strip(
                                            "/").split("/")[-1] if st.session_state.editor.get("url") else "api"
                                        st.session_state.tab2_excel_filename = f"API_Test_Report_{endpoint_name}_{timestamp}.xlsx"

                                        st.success(
                                            "✅ File báo cáo chuyên nghiệp đã sẵn sàng! Kéo xuống dưới để tải.")

                                        # Hiển thị preview
                                        with st.expander("📊 Xem trước báo cáo", expanded=True):
                                            col1, col2, col3 = st.columns(3)
                                            with col1:
                                                st.metric(
                                                    "Tổng testcase", total_cases)
                                            with col2:
                                                st.metric(
                                                    "Pass", success_cases)
                                            with col3:
                                                st.metric("Fail", fail_cases)

                                            st.progress(success_rate / 100)
                                            st.caption(
                                                f"Tỷ lệ thành công: {success_rate:.1f}%")

                                    except Exception as e:
                                        st.error(
                                            f"Lỗi khi tạo file Excel: {str(e)}")
                                        import traceback
                                        st.code(traceback.format_exc())

                            else:
                                st.warning("Không tạo được báo cáo HTML.")

                            st.success("✓ Đã chạy collection xong!")

                        except Exception as e:
                            st.error(f"Lỗi khi chạy Newman: {str(e)}")
                            import traceback
                            st.code(traceback.format_exc())

            with run_cols[1]:
                if st.button("🛠️ Self-Heal Collection", type="secondary", use_container_width=True,
                             disabled=not st.session_state.get("tab2_actual_map")):
                    if "generated_testcases" not in st.session_state or not st.session_state.generated_testcases:
                        st.error(
                            "Chưa có testcase gốc nào! Vui lòng sinh testcase trước.")
                        st.stop()

                    actual_map = st.session_state.get("tab2_actual_map", {})
                    if not actual_map:
                        st.error(
                            "Không có actual responses. Hãy chạy collection lại.")
                        st.stop()

                    with st.spinner("Đang sửa bằng actual từ run mới..."):
                        try:
                            st.info(
                                f"Đọc từ actual map: **{len(actual_map)}** actual responses")

                            # Heal theo thứ tự
                            fixed_testcases = []
                            healed_count = 0

                            for idx, tc in enumerate(st.session_state.generated_testcases):
                                tc_copy = tc.copy()
                                if idx in actual_map:
                                    actual = actual_map[idx]
                                    tc_copy["expected_status"] = actual.get(
                                        "status", 200)
                                    try:
                                        tc_copy["expected_body"] = json.loads(
                                            actual.get("body", "{}"))
                                    except:
                                        tc_copy["expected_body"] = actual.get(
                                            "body", {})
                                    tc_copy["_healed"] = True
                                    healed_count += 1
                                else:
                                    tc_copy["_healed"] = False

                                fixed_testcases.append(tc_copy)

                            st.success(
                                f"Đã self-heal **{healed_count}/{len(fixed_testcases)}** testcase!")

                            healed_collection = generate_postman_collection(
                                testcases=fixed_testcases,
                                base_method=st.session_state.editor["method"],
                                base_url=st.session_state.editor["url"],
                                base_headers=st.session_state.editor["headers"],
                                response_sample=None,
                                request_body_sample=st.session_state.editor.get(
                                    "body_raw", {})
                            )

                            collection_json = json.dumps(
                                healed_collection, indent=2, ensure_ascii=False)
                            st.session_state.last_fixed_collection_json = collection_json

                            endpoint_name = urlparse(st.session_state.editor["url"]).path.strip(
                                "/").split("/")[-1] if st.session_state.editor.get("url") else "endpoint"
                            file_name = f"SELF_HEALED_{st.session_state.editor['method']}_{endpoint_name}_{len(fixed_testcases)}_healed.json"

                            st.download_button(
                                label=f"⬇️ Tải Collection Self-Healed ({len(fixed_testcases)} requests)",
                                data=collection_json,
                                file_name=file_name,
                                mime="application/json",
                                use_container_width=True
                            )

                            st.balloons()

                        except Exception as e:
                            st.error(f"Lỗi khi self-heal: {str(e)}")
                            import traceback
                            st.code(traceback.format_exc())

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
