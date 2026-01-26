import io
import os
import subprocess as sp
import tempfile
import time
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
from components.utils import parse_curl_command, parse_headers, flatten_json, parse_body, resolve_ref
from components.generators import (
    generate_postman_collection,
    generate_pre_request_script,
    generate_postman_test,
    generate_advanced_testcases_with_ai,
    generate_postman_test_from_ai_case,
    generate_testcases_from_swagger
)
from components.ui import render_dynamic_config, render_assertion_ui, render_header_config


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
    "actual_responses_temp_path": None  # Mới: lưu đường dẫn file actual tạm
}

for key, value in defaults.items():
    if key not in st.session_state:
        if isinstance(value, dict):
            st.session_state[key] = value.copy()
        else:
            st.session_state[key] = value

st.set_page_config(
    page_title="API Testcase → Postman Script Generator", layout="wide")
st.title("API Testcase → Postman Script Generator")

# ====================== TỰ ĐỘNG DETECT SERVICE TỪ SWAGGER FILES ======================
current_dir = os.path.dirname(os.path.abspath(__file__))
json_files = [f for f in os.listdir(current_dir) if f.lower().endswith(
    '.json') and "collection" not in f.lower()]

if json_files:
    all_swagger = {}
    for file in json_files:
        try:
            with open(os.path.join(current_dir, file), "r", encoding="utf-8") as f:
                data = json.load(f)
            all_swagger[file] = data
        except Exception as e:
            st.warning(f"Không load được {file}: {e}")
    st.session_state.all_swagger_files = all_swagger
else:
    st.warning("⚠️ Không tìm thấy file Swagger JSON nào → Tool dùng AI thuần túy")
    st.session_state.all_swagger_files = {}


def detect_swagger_for_endpoint(url, method="GET"):
    if not url or not st.session_state.all_swagger_files:
        return None, None
    parsed_url = urlparse(url)
    url_netloc = parsed_url.netloc.lower()
    url_path = parsed_url.path.lower()
    url_scheme = parsed_url.scheme.lower() or "https"
    all_swagger_items = list(st.session_state.all_swagger_files.items())
    if len(all_swagger_items) == 1:
        file_name, swagger = all_swagger_items[0]
        paths = swagger.get("paths", {})
        for swagger_path in paths.keys():
            sp_lower = swagger_path.lower().strip("/")
            if url_path.endswith(sp_lower) or sp_lower.endswith(url_path.strip('/')):
                if method.lower() in paths[swagger_path]:
                    st.info(
                        f"🔍 Chỉ có 1 file Swagger ({file_name}) → Tự động sử dụng")
                    return swagger, file_name
        st.info(
            f"🔍 Chỉ có 1 file Swagger ({file_name}) → Dùng dù path chưa match hoàn hảo")
        return swagger, file_name
    best_match = None
    best_file = None
    best_score = 0
    for file_name, swagger in all_swagger_items:
        paths = swagger.get("paths", {})
        if not paths:
            continue
        base_hosts = set()
        base_paths = set()
        base_schemes = set()
        for server in swagger.get("servers", []):
            server_url = server.get("url", "").strip("/")
            if server_url:
                parsed = urlparse(
                    server_url if "://" in server_url else "https://" + server_url)
                if parsed.netloc:
                    base_hosts.add(parsed.netloc.lower())
                if parsed.path:
                    base_paths.add(parsed.path.lower().strip("/"))
                if parsed.scheme:
                    base_schemes.add(parsed.scheme.lower())
        if not base_hosts:
            host = swagger.get("host")
            if host:
                base_hosts.add(host.lower())
            base_path = swagger.get("basePath", "").lower().strip("/")
            if base_path:
                base_paths.add(base_path)
            for scheme in swagger.get("schemes", ["https"]):
                base_schemes.add(scheme.lower())
        score = 0
        if any(url_netloc == h or url_netloc.endswith("." + h) for h in base_hosts):
            score += 1000
        if url_scheme in base_schemes:
            score += 100
        normalized_path = url_path
        for bp in base_paths:
            if bp and normalized_path.startswith("/" + bp):
                normalized_path = normalized_path[len("/" + bp):]
                break
        path_matched = False
        for swagger_path in paths.keys():
            sp = swagger_path.lower().strip("/")
            if (normalized_path == "/" + sp or normalized_path.strip("/") == sp or normalized_path.endswith("/" + sp)):
                score += 500
                if method.lower() in paths[swagger_path]:
                    score += 300
                path_matched = True
                break
        if not path_matched:
            common_segments = max(len(set(normalized_path.split(
                "/")) & set(p.lower().strip("/").split("/"))) for p in paths.keys())
            score += common_segments * 20
        if score > best_score:
            best_score = score
            best_match = swagger
            best_file = file_name
    if best_match:
        st.info(f"🔍 Đã detect service: **{best_file}** (score: {best_score})")
        return best_match, best_file
    else:
        st.warning(
            "⚠️ Không detect được service nào từ URL này dựa trên Swagger có sẵn.")
        return None, None


st.session_state.detect_swagger_for_endpoint = detect_swagger_for_endpoint

tab1, tab2, tab3 = st.tabs(["Từ Excel", "Paste cURL", "Run & Heal Collection"])

# ==================== TAB 1: TỪ EXCEL ====================
with tab1:
    uploaded_file = st.file_uploader(
        "Upload file Excel testcase", type=["xlsx"])
    if uploaded_file is None:
        st.info("Vui lòng upload file Excel để sử dụng tab này.")
    else:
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
        st.subheader("Danh sách testcase")
        st.dataframe(df)
        selected_tc = st.selectbox("Chọn testcase", df["tc_id"].tolist())
        if st.session_state.current_tc != selected_tc:
            st.session_state.current_tc = selected_tc
            st.session_state.response_json_excel = None
            st.session_state.response_status_code = None
            st.session_state.dynamic_configs = {}
            st.session_state.header_configs = {}
        row = df[df["tc_id"] == selected_tc].iloc[0]
        method = row["method"]
        endpoint = row["endpoint"]
        expected_status_from_excel = row["expected_status"]
        body_type = str(row.get("body_type", "")).lower()
        headers_raw = row.get("headers")
        body_raw = row.get("body")
        st.subheader("Thực thi API từ Excel")
        if st.button("Chạy API (Excel)", key="run_excel"):
            try:
                headers = parse_headers(headers_raw, body_type)
                mode, body = parse_body(body_type, body_raw)
                kwargs = {"method": method, "url": endpoint,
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
                if response.status_code != expected_status_from_excel:
                    st.warning(
                        f"⚠️ Mã trạng thái không khớp: nhận {response.status_code}, mong đợi {expected_status_from_excel}")
            except Exception as e:
                st.error(str(e))
        if st.session_state.response_json_excel is not None:
            st.write("**Kết quả API (Excel):**")
            st.write("**Mã trạng thái HTTP:**",
                     st.session_state.response_status_code)
            st.json(st.session_state.response_json_excel)
            render_dynamic_config(row, body_raw, body_type, selected_tc, df)
            render_header_config(headers_raw, body_type, selected_tc, df)
            render_assertion_ui(row, st.session_state.response_json_excel,
                                expected_status_from_excel, prefix="excel")
            assertions_current = st.session_state.get("assertions_excel", {})
            if assertions_current:
                st.subheader("📜 Postman Scripts từ Excel")
                pre_script = generate_pre_request_script(row, st.session_state.dynamic_configs, st.session_state.header_configs,
                                                         save_to_collection=st.session_state.save_to_collection,
                                                         collection_var_name=st.session_state.collection_var_name)
                st.markdown("### Pre-request Script")
                st.code(pre_script, language="javascript")
                test_script = generate_postman_test(
                    assertions_current, st.session_state.get("selected_status_excel", 200))
                st.markdown("### Test Script")
                st.code(test_script, language="javascript")

# ==================== TAB 2: PASTE cURL + GEN AI ====================
with tab2:
    st.subheader("Paste cURL hoặc Chỉnh sửa Thủ công")

    if st.button("🗑️ Xóa dữ liệu cũ", type="primary", key="clear_editor_btn"):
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

    curl_input = st.text_area("## Paste cURL command vào đây (sau khi paste, ấn ra ngoài để tự động parse)",
                              height=150, key="curl_input_area",
                              placeholder="curl 'https://app.easypos.vn/...' -H 'Authorization: Bearer ...' ...")

    if st.button("Parse cURL & Fill Editor", type="primary", key="parse_fill_btn"):
        if curl_input.strip():
            try:
                parsed = parse_curl_command(curl_input)
                base_url = parsed["url"]
                query_params = {}
                if "?" in parsed["url"]:
                    base_url, query_str = parsed["url"].split("?", 1)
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

    st.markdown("### Request Editor")
    col_method, col_url, col_spacer, col_send = st.columns([1, 5, 1, 1.2])
    with col_method:
        st.session_state.editor["method"] = st.selectbox("Method",
                                                         ["GET", "POST", "PUT", "PATCH",
                                                             "DELETE", "HEAD", "OPTIONS"],
                                                         index=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"].index(
                                                             st.session_state.editor["method"]),
                                                         key=f"method_{st.session_state.editor_version}")
    with col_url:
        st.session_state.editor["url"] = st.text_input("URL", value=st.session_state.editor["url"],
                                                       key=f"url_{st.session_state.editor_version}", placeholder="https://app.easypos.vn/api/users")
    with col_send:
        if st.button("Send ➤", type="primary", key="run_curl_btn"):
            try:
                url_input = st.session_state.editor["url"].strip()
                if not url_input:
                    st.error(
                        "❌ Vui lòng nhập URL trước khi gửi request! (Ví dụ: https://api.example.com/users)")
                    st.stop()
                # Tự động thêm https:// nếu người dùng quên scheme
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
                # Hiển thị URL cuối cùng để người dùng xác nhận
                st.info(f"Đang gửi request tới: **{full_url}**")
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
                            uploaded_file = item.get("uploaded_file")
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
                    raw_body = st.session_state.editor["body_raw"].strip()
                    if raw_body:
                        content_type = headers.get("Content-Type", "").lower()
                        if "application/json" in content_type or raw_body.startswith(("{", "[")):
                            try:
                                kwargs["json"] = json.loads(raw_body)
                            except json.JSONDecodeError as e:
                                st.error(f"JSON body không hợp lệ: {e}")
                                st.stop()
                        else:
                            kwargs["data"] = raw_body
                # Gửi request
                response = requests.request(**kwargs)
                st.session_state.curl_response = response
                st.session_state.response_status_code = response.status_code
                content_type_resp = response.headers.get('content-type', '')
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
                # Detect Swagger (phần còn lại giữ nguyên)
                url_for_detect = st.session_state.editor["url"]
                method_for_detect = st.session_state.editor["method"].upper()
                if url_for_detect and url_for_detect.strip():
                    swagger_data, swagger_file = st.session_state.detect_swagger_for_endpoint(
                        url_for_detect, method_for_detect)
                    if swagger_data:
                        st.session_state.swagger_data = swagger_data
                        st.session_state.swagger_file = swagger_file
                        st.success(
                            f"🟢 Đã detect Swagger thành công từ file: **{swagger_file}**")
                    else:
                        st.session_state.swagger_data = None
                        st.session_state.swagger_file = None
                        st.warning(
                            "⚠️ Không match được Swagger nào cho endpoint này")
                    st.rerun()
            except requests.exceptions.MissingSchema:
                st.error(
                    "URL không hợp lệ (thiếu http/https). Vui lòng kiểm tra và nhập URL đầy đủ!")
            except requests.exceptions.RequestException as req_err:
                st.error(f"Lỗi kết nối hoặc request: {str(req_err)}")
            except Exception as e:
                st.error(f"Lỗi không xác định khi gửi request: {str(e)}")
                import traceback
                st.code(traceback.format_exc(), language="python")

    tab_params, tab_headers, tab_body = st.tabs(
        ["Query Params", "Headers", "Body"])

    with tab_params:
        st.markdown("**Query Parameters**")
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
            key = str(row["Key"]).strip() if pd.notna(row["Key"]) else ""
            if key:
                value = str(row["Value"]) if pd.notna(row["Value"]) else ""
                new_params[key] = value
        st.session_state.editor["query_params"] = new_params

    with tab_headers:
        st.markdown("**Headers**")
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
            key = str(row["Key"]).strip() if pd.notna(row["Key"]) else ""
            if key:
                value = str(row["Value"]) if pd.notna(row["Value"]) else ""
                new_headers[key] = value
        st.session_state.editor["headers"] = new_headers

    with tab_body:
        if "body_type" not in st.session_state.editor:
            st.session_state.editor["body_type"] = "none"
        if "body_formdata" not in st.session_state.editor:
            st.session_state.editor["body_formdata"] = {}
        if "body_urlencoded" not in st.session_state.editor:
            st.session_state.editor["body_urlencoded"] = {}
        if "body_raw" not in st.session_state.editor:
            st.session_state.editor["body_raw"] = ""
        current_body_type = st.session_state.editor["body_type"]
        body_options = ["none", "form-data", "x-www-form-urlencoded", "raw"]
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
                        st.markdown(f"**Upload file cho field: `{key}`**")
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
                key = str(row["Key"]).strip() if pd.notna(row["Key"]) else ""
                if key:
                    value = str(row["Value"]) if pd.notna(row["Value"]) else ""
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
    if "curl_response" in st.session_state and st.session_state.curl_response is not None:
        response = st.session_state.curl_response
        st.markdown("### Response")
        col_status, col_time = st.columns([2, 3])
        with col_status:
            st.metric("Status Code", response.status_code)
        with col_time:
            elapsed = response.elapsed.total_seconds()
            st.caption(f"Time: {elapsed:.2f}s")
        st.markdown("### Response Body")
        if "curl_response_json" in st.session_state:
            if st.session_state.get("is_json_response", False):
                st.json(st.session_state.curl_response_json)
            else:
                st.code(st.session_state.curl_response_json, language=None)
        else:
            st.info("Response body rỗng hoặc chưa parse được")
    else:
        st.info("Bấm **Send** để xem response.")

    # ====================== GEN TESTCASE THÔNG MINH VỚI BATCH ======================
    st.markdown("### Gen Testcase")
    detected_swagger = st.session_state.get("swagger_data")
    detected_file = st.session_state.get("swagger_file")
    if not detected_swagger and st.session_state.editor.get("url"):
        full_url = st.session_state.editor["url"].strip()
        method = st.session_state.editor["method"].lower()
        detected_swagger, detected_file = st.session_state.detect_swagger_for_endpoint(
            full_url, method)
    resolved_schema = None
    operation = None
    current_path = ""
    current_method = st.session_state.editor["method"].lower()
    if detected_swagger and st.session_state.editor.get("url"):
        current_path = urlparse(st.session_state.editor["url"]).path.lower()
        for path, methods in detected_swagger.get("paths", {}).items():
            if current_path == path.lower() or current_path.endswith(path.lower()):
                if current_method in [m.lower() for m in methods.keys()]:
                    operation = methods[current_method]
                    break
        if operation and operation.get("requestBody"):
            json_schema = (operation["requestBody"].get("content", {}).get("application/json", {}).get("schema") or
                           operation["requestBody"].get("content", {}).get("*/*", {}).get("schema"))
            if json_schema:
                resolved_schema = resolve_ref(json_schema, detected_swagger)
    num_fields = len(resolved_schema.get("properties", {})
                     ) if resolved_schema else 6
    num_required = len(resolved_schema.get(
        "required", [])) if resolved_schema else 0
    important_fields = ["code", "name", "percentage",
                        "amount", "vatRate", "statusSale", "description", "id"]
    num_important = len([f for f in important_fields if f in resolved_schema.get(
        "properties", {})]) if resolved_schema else 0
    has_number_fields = any(schema.get("type") == "number" or schema.get("format") in [
                            "int32", "double"] for schema in resolved_schema.get("properties", {}).values()) if resolved_schema else False
    has_string_fields = any(schema.get("type") == "string" for schema in resolved_schema.get(
        "properties", {}).values()) if resolved_schema else False
    base_score = num_fields * 2
    required_bonus = num_required * 4
    important_bonus = num_important * 4
    type_bonus = (6 if has_number_fields else 0) + \
        (6 if has_string_fields else 0)
    suggested_total = int(base_score + required_bonus +
                          important_bonus + type_bonus)
    suggested_total = max(20, min(60, suggested_total))
    if detected_swagger:
        st.info(f"🔍 Schema có **{num_fields} fields** (trong đó **{num_important} field quan trọng** như code, name, amount...) → "
                f"**Đề xuất sinh {suggested_total} testcase** để bao quát đầy đủ validation thực tế")
    else:
        st.info(
            "🔵 Không có Swagger → Đề xuất sinh **25 testcase** dựa trên request/response thực tế")
        suggested_total = 25

    col_gen, col_info = st.columns([2, 3])
    with col_gen:
        gen_option = st.radio("Chọn cách sinh testcase",
                              [f"Batch 1: Positive + Validation cơ bản (~{min(25, suggested_total)} case) – Nhanh nhất",
                               f"Toàn bộ (~{suggested_total} case, tự động chia {max(1, (suggested_total-1)//25 + 1)} batch) – Bao quát nhất",
                               "Tùy chỉnh số lượng"], index=1, key="gen_option_radio")
        if "Tùy chỉnh" in gen_option:
            target_total = st.number_input("Số testcase muốn sinh",
                                           min_value=10,
                                           max_value=100,  # Tăng lên
                                           value=min(suggested_total, 100),
                                           step=5,
                                           key="custom_num_cases")

            # Nếu cẫn max
            # target_total = st.number_input("Số testcase muốn sinh",
            #                    min_value=10,
            #                    value=suggested_total,  # Không cần max_value
            #                    step=5,
            #                    key="custom_num_cases")
        else:
            target_total = suggested_total
        if st.button("Gen Testcase", type="primary", key="gen_btn_curl", use_container_width=True):
            if "curl_response" not in st.session_state:
                st.warning(
                    "Vui lòng bấm **Send** trước để có response thực tế!")
                st.stop()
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
            all_testcases = []
            for batch_idx, (batch_size, focus) in enumerate(batches):
                st.markdown(
                    f"### 🧠 Đang sinh batch {batch_idx + 1}/{len(batches)} — {focus} (~{batch_size} case)")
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
                    batch_testcases = generate_advanced_testcases_with_ai(
                        request_info=request_info, response_info=response_info, api_key=api_key, model=model, extra_prompt=enhanced_prompt)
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
                st.error("Không sinh được testcase nào từ tất cả batch.")

    with col_info:
        if st.session_state.get("swagger_data"):
            st.success("🟢 **Có Swagger → AI dùng schema!**")
        else:
            st.info("🔵 Không có Swagger → AI sinh dựa trên request/response thực tế")
        st.selectbox("Chọn AI model",
                     ["Grok (xAI)", "Gemini 3 Pro Preview (Thinking)", "Gemini 3 Flash Preview (Nhanh nhất)",
                      "Deep Research Pro Preview (Nghiên cứu sâu)", "Gemini 2.5 Pro (Ổn định)", "GPT-4o (OpenAI)"],
                     key="ai_model_select", index=4)

    # ====================== DANH SÁCH TESTCASE + NÚT TẠO COLLECTION BAN ĐẦU ======================
    if "generated_testcases" in st.session_state and st.session_state.generated_testcases:
        testcases = st.session_state.generated_testcases
        st.markdown(
            f"### 📋 Danh sách **{len(testcases)} testcase** được sinh tự động (tổng từ tất cả batch)")

        for idx, tc in enumerate(testcases, start=1):
            ai_name = (tc.get('name') or "").strip() or f"Testcase {idx}"

            # FIX: Loại bỏ phần "TCxx_" cũ (nếu AI sinh tên có TC01_, TC02_ ở mỗi batch)
            cleaned_name = ai_name
            if ai_name.lower().startswith("tc") and "_" in ai_name:
                parts = ai_name.split("_", 1)
                if len(parts) > 1 and parts[0].lower().startswith("tc") and parts[0][2:].isdigit():
                    cleaned_name = parts[1].strip()  # Giữ phần tên sau "TCxx_"

            # Luôn thêm STT toàn cục từ 01 đến cuối (không reset mỗi batch)
            tc_name = f"TC{idx:02d}_{cleaned_name}"

            tc_desc = tc.get('description', '')
            tc_type = tc.get('type', 'Unknown')
            badge = {"Positive": "🟢", "Negative": "🔴", "Validation": "🟡",
                     "Edge": "🟠", "Security": "⚫"}.get(tc_type, "🔵")
            with st.expander(f"{badge} {tc_name} — {tc_desc}", expanded=False):
                st.write(f"**Type:** {tc_type}")
                st.write(
                    f"**Expected Status:** {tc.get('expected_status', 200)}")
                if tc.get("modified_request"):
                    st.json(tc["modified_request"], expanded=False)
                if tc.get("expected_body"):
                    st.json(tc["expected_body"], expanded=False)

        st.markdown("---")
        if st.button(f"Tạo Postman Collection ({len(testcases)} Testcases)", type="primary", use_container_width=True):
            with st.spinner("Đang tạo Postman Collection..."):
                collection = generate_postman_collection(
                    testcases=testcases,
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
                for idx, tc in enumerate(testcases, start=1):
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
                    label=f"⬇️ Tải Expected Responses JSON ({len(testcases)} items)",
                    data=expected_json,
                    file_name=expected_filename,
                    mime="application/json",
                    use_container_width=True
                )

                endpoint_name = urlparse(st.session_state.editor["url"]).path.strip(
                    "/").split("/")[-1] if st.session_state.editor.get("url") else "endpoint"
                file_name = f"AI_Generated_{st.session_state.editor['method'].upper()}_{endpoint_name}_{len(testcases)}_cases.json"

                st.download_button(
                    label=f"⬇️ Tải Postman Collection ({len(testcases)} requests)",
                    data=collection_json,
                    file_name=file_name,
                    mime="application/json",
                    use_container_width=True
                )
                st.success("Đã tạo thành công Postman Collection!")
                st.balloons()
    else:
        st.info("Chưa có testcase nào được sinh. Vui lòng bấm 'Gen Testcase' trước.")
        # Gen testcase từ AI
    # if st.button("⬇️ Export AI Testcases - Báo cáo Chuyên nghiệp", key="export_professional_report_btn"):
    #     with st.spinner("Đang tạo báo cáo testcase chuyên nghiệp..."):
    #         wb = Workbook()
    #         ws_cover = wb.active
    #         ws_cover.title = "Cover"

    #         # ─── SHEET COVER ────────────────────────────────────────
    #         title_font = Font(name='Calibri', size=20,
    #                           bold=True, color="1F4E78")
    #         subtitle_font = Font(name='Calibri', size=14, bold=True)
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
    #         ws_cover['B5'] = datetime.now().strftime("%d/%m/%Y %H:%M")
    #         ws_cover['A6'] = "Người tạo:"
    #         ws_cover['B6'] = "Phạm Minh Đức"
    #         ws_cover['A7'] = "Số lượng testcase:"
    #         ws_cover['B7'] = len(st.session_state.generated_testcases)

    #         for row in range(4, 8):
    #             ws_cover[f'A{row}'].font = subtitle_font
    #             ws_cover[f'B{row}'].font = normal_font

    #         ws_cover.column_dimensions['A'].use_container_width = 20
    #         ws_cover.column_dimensions['B'].use_container_width = 60

    #         # ─── SHEET SUMMARY ──────────────────────────────────────
    #         ws_summary = wb.create_sheet("Summary", 1)

    #         ws_summary['A1'] = "THỐNG KÊ TESTCASE"
    #         ws_summary['A1'].font = Font(bold=True, size=16, color="1F4E78")
    #         ws_summary.merge_cells('A1:D1')
    #         ws_summary['A1'].alignment = Alignment(horizontal="center")

    #         headers_summary = ["Loại Testcase",
    #                            "Số lượng", "Tỷ lệ (%)", "Mô tả ngắn"]
    #         for col, h in enumerate(headers_summary, 1):
    #             cell = ws_summary.cell(3, col, h)
    #             cell.font = Font(bold=True)
    #             cell.fill = PatternFill("solid", start_color="D9EAD3")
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
    #         tab = Table(displayName="SummaryTable", ref=f"A3:D{row-1}")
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
    #                 cell.alignment = Alignment(wrap_text=True, vertical="top")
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
    #                             start_color="C6EFCE", fill_type="solid")
    #                     elif 400 <= value < 500:
    #                         cell.fill = PatternFill(
    #                             start_color="FFC7CE", fill_type="solid")
    #                     else:
    #                         cell.fill = PatternFill(
    #                             start_color="FFD966", fill_type="solid")

    #         # Tự động use_container_width + freeze
    #         col_use_container_widths = [6, 10, 25, 12, 10, 45, 8, 50, 30, 50, 12, 50]
    #         for col, use_container_width in enumerate(col_use_container_widths, 1):
    #             ws_tc.column_dimensions[get_column_letter(col)].use_container_width = use_container_width

    #         ws_tc.freeze_panes = "A2"

    #         # Thêm Table style cho dễ filter
    #         tab_ref = f"A1:L{len(st.session_state.generated_testcases)+1}"
    #         tab_tc = Table(displayName="TestcasesTable", ref=tab_ref)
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
    # ====================== RUN POSTMAN COLLECTION ======================
    st.markdown("## Run Postman Collection")

    run_key = f"run_collection_btn_{st.session_state.get('editor_version', 0)}"

    if st.button("Run Collection", type="secondary", use_container_width=True, key=run_key):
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
                collection_path = os.path.join(tmp_dir, "collection.json")
                json_report_path = os.path.join(tmp_dir, "report.json")
                html_report_path = os.path.join(tmp_dir, "report.html")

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

                if result.stdout:
                    with st.expander("📋 Newman CLI Output", expanded=False):
                        st.code(result.stdout, language="bash")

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

                    st.markdown("### 📊 Báo cáo chi tiết Newman (htmlextra)")
                    st.components.v1.html(
                        html_content, height=1000, scrolling=True)

                    # Thông báo đường dẫn file
                    st.info(f"📂 Thư mục tạm (không tự xóa): **{tmp_dir}**")
                    st.markdown(
                        f"- Mở thư mục này bằng Explorer để theo dõi trực tiếp các file.")
                    st.success(
                        f"✅ File report.html đã lưu tại: **{html_report_path}**")
                    st.markdown(
                        f"→ Double-click file **report.html** trong thư mục trên để mở trực tiếp")

                    # ─── TRÍCH XUẤT DỮ LIỆU CHI TIẾT TỪ CẢ JSON VÀ HTML REPORT ────────
                    with st.spinner("Tự động trích xuất dữ liệu chi tiết từ cả JSON và HTML report..."):
                        request_details = []

                        # 1. Parse JSON report để lấy thông tin chính xác
                        if os.path.exists(json_report_path):
                            try:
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
                                            table = parent_div.find('table')
                                            if table:
                                                rows = table.find_all('tr')
                                                for row in rows:
                                                    cols = row.find_all('td')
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
                                        item = execution.get('item', {})
                                        request_info = execution.get(
                                            'request', {})
                                        response_info = execution.get(
                                            'response', {})

                                        # Lấy description/mô tả từ JSON (thay vì name)
                                        # Ưu tiên lấy từ description, nếu không có thì dùng name
                                        description_raw = item.get(
                                            'description', '')

                                        # Xử lý description nếu là dictionary
                                        if isinstance(description_raw, dict):
                                            # Thử lấy từ key 'content' hoặc convert to string
                                            description = description_raw.get(
                                                'content', str(description_raw))
                                        elif isinstance(description_raw, str):
                                            description = description_raw
                                        else:
                                            description = str(
                                                description_raw) if description_raw else ""

                                        # Nếu description rỗng, dùng name
                                        if not description or description.strip() == "":
                                            description = item.get(
                                                'name', f"Testcase {idx+1}")

                                        # Status từ JSON
                                        actual_status = response_info.get(
                                            'code', 0)  # 0 nếu không có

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

                                        # Tạo record với mô tả thay vì tên request
                                        req_detail = {
                                            "index": idx,
                                            "mo_ta": description,  # Đổi thành "mo_ta"
                                            "actual_status": actual_status,
                                            "request_headers": json.dumps(request_headers, ensure_ascii=False, indent=2) if request_headers else "{}",
                                            "request_body": request_body,
                                            "response_body": response_body
                                        }

                                        request_details.append(req_detail)

                            except Exception as e:
                                st.error(f"Lỗi khi parse report: {str(e)}")
                                import traceback
                                st.code(traceback.format_exc())
                        else:
                            st.warning("Không tìm thấy JSON report")

                        # Lưu vào session state
                        st.session_state.tab2_request_details = request_details

                        if request_details:
                            st.success(
                                f"✅ Đã map thành công **{len(request_details)}** request")

                            # Hiển thị preview chi tiết hơn
                            st.markdown("### 👁️ Preview dữ liệu đã map")
                            preview_data = []
                            # Chỉ hiển thị 5 request đầu
                            for i, req in enumerate(request_details[:5]):
                                # Lấy thông tin status thực tế
                                status_display = req["actual_status"]
                                if status_display == 0:
                                    status_display = "N/A"

                                # Kiểm tra xem có body không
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
                                if request_details:
                                    first_req = request_details[0]
                                    with st.expander("📋 Chi tiết Request đầu tiên", expanded=True):
                                        col1, col2 = st.columns(2)
                                        with col1:
                                            # Hiển thị mô tả dạng text thay vì metric
                                            st.markdown(
                                                f"**Mô tả:** {first_req['mo_ta']}")
                                        with col2:
                                            st.metric(
                                                "Status", first_req["actual_status"])

                                        st.markdown("#### Request Headers")
                                        if first_req["request_headers"] not in ["{}", ""]:
                                            try:
                                                headers_json = json.loads(
                                                    first_req["request_headers"])
                                                st.json(headers_json)
                                            except:
                                                st.code(
                                                    first_req["request_headers"])
                                        else:
                                            st.info("Không có headers")

                                        st.markdown("#### Request Body")
                                        if first_req["request_body"] not in ["{}", ""]:
                                            try:
                                                body_json = json.loads(
                                                    first_req["request_body"])
                                                st.json(body_json)
                                            except:
                                                st.code(
                                                    first_req["request_body"])
                                        else:
                                            st.info("Không có request body")

                                        st.markdown("#### Response Body")
                                        if first_req["response_body"] not in ["{}", ""]:
                                            try:
                                                resp_json = json.loads(
                                                    first_req["response_body"])
                                                st.json(resp_json)
                                            except:
                                                st.code(
                                                    first_req["response_body"])
                                        else:
                                            st.info("Không có response body")
                        else:
                            st.warning("⚠️ Không map được request nào")

                    # ─── TẠO EXCEL BÁO CÁO CHUYÊN NGHIỆP ────────
                    with st.spinner("Tạo file Excel báo cáo chuyên nghiệp..."):
                        try:
                            from openpyxl.worksheet.datavalidation import DataValidation

                            wb = Workbook()

                            # ==================== SHEET COVER ====================
                            ws_cover = wb.active
                            ws_cover.title = "Cover"

                            # Title
                            title_font = Font(
                                name='Calibri', size=22, bold=True, color="1F4E78")
                            subtitle_font = Font(
                                name='Calibri', size=14, bold=True, color="2F5496")
                            normal_font = Font(name='Calibri', size=11)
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
                                ("Collection:", "AI Generated Collection"),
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
                                for col in [1, 2]:  # Column A and B
                                    cell = ws_cover.cell(row=row, column=col)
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
                                ("Tỷ lệ thành công:", f"{success_rate:.1f}%")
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
                                    cell = ws_cover.cell(row=row, column=col)
                                    cell.border = Border(
                                        left=Side(style='thin'),
                                        right=Side(style='thin'),
                                        top=Side(style='thin'),
                                        bottom=Side(style='thin')
                                    )

                            # Điều chỉnh độ rộng cột
                            ws_cover.column_dimensions['A'].use_container_width = 25
                            ws_cover.column_dimensions['B'].use_container_width = 40

                            # ==================== SHEET TESTCASE DETAILS ====================
                            ws_detail = wb.create_sheet(
                                "Chi tiết Testcases", 0)

                            # Headers với cột Pass/Fail
                            headers = [
                                "STT", "Mô tả Testcase", "Actual Status",
                                "Kết quả", "Tester Review",  # Thêm cột Pass/Fail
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
                                cell = ws_detail.cell(1, col_num, header)
                                cell.fill = header_fill
                                cell.font = header_font
                                cell.alignment = header_alignment
                                cell.border = Border(
                                    left=Side(style='medium', color="1F4E78"),
                                    right=Side(style='medium', color="1F4E78"),
                                    top=Side(style='medium', color="1F4E78"),
                                    bottom=Side(style='medium', color="1F4E78")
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
                                actual_status = req.get("actual_status", 0)

                                # Xác định kết quả tự động dựa trên status
                                if 200 <= actual_status < 300:
                                    auto_result = "✅ PASS"
                                    result_color = "C6EFCE"  # Xanh nhạt
                                elif 400 <= actual_status < 600:
                                    auto_result = "❌ FAIL"
                                    result_color = "FFC7CE"  # Đỏ nhạt
                                else:
                                    auto_result = "⚠️ UNKNOWN"
                                    result_color = "FFEB9C"  # Vàng nhạt

                                row_data = [
                                    i + 1,
                                    req.get("mo_ta", f"Testcase {i+1}"),
                                    actual_status if actual_status != 0 else "N/A",
                                    auto_result,  # Kết quả tự động
                                    "",  # Để tester review (rỗng ban đầu)
                                    req.get("request_headers", "{}"),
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
                                        left=Side(style='thin',
                                                  color="D9D9D9"),
                                        right=Side(
                                            style='thin', color="D9D9D9"),
                                        top=Side(style='thin', color="D9D9D9"),
                                        bottom=Side(
                                            style='thin', color="D9D9D9")
                                    )

                                    # Tô màu cột status
                                    if col_idx == 3:  # Actual Status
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
                                    elif col_idx == 4:  # Kết quả
                                        cell.fill = PatternFill(
                                            "solid", start_color=result_color)
                                        cell.font = Font(bold=True)

                                    # Tô màu xen kẽ cho các dòng
                                    elif col_idx == 1 and i % 2 == 1:  # Dòng lẻ
                                        cell.fill = PatternFill(
                                            "solid", start_color="F2F2F2")

                                    # Định dạng cho cột tester review
                                    elif col_idx == 5:  # Tester Review
                                        cell.fill = PatternFill(
                                            "solid", start_color="E2EFDA")  # Xanh rất nhạt

                                        # Áp dụng data validation
                                        dv.add(cell)

                            # Điều chỉnh độ rộng cột
                            col_use_container_widths = [
                                8, 60, 15, 15, 20, 40, 60, 60]
                            for col, use_container_width in enumerate(col_use_container_widths, 1):
                                ws_detail.column_dimensions[get_column_letter(
                                    col)].use_container_width = use_container_width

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
                            ws_summary = wb.create_sheet("Tổng kết", 1)

                            # Title
                            ws_summary['A1'] = "TỔNG KẾT KẾT QUẢ KIỂM THỬ"
                            ws_summary['A1'].font = Font(
                                name='Calibri', size=16, bold=True, color="1F4E78")
                            ws_summary.merge_cells('A1:D1')
                            ws_summary['A1'].alignment = Alignment(
                                horizontal="center")

                            # Headers
                            summary_headers = ["Loại kết quả",
                                               "Số lượng", "Tỷ lệ", "Ghi chú"]
                            for col_num, header in enumerate(summary_headers, 1):
                                cell = ws_summary.cell(3, col_num, header)
                                cell.font = Font(bold=True, color="FFFFFF")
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
                                percentage = (count / total *
                                              100) if total > 0 else 0

                                # Điền dữ liệu
                                ws_summary.cell(row, 1, status_type)
                                ws_summary.cell(row, 2, count)
                                ws_summary.cell(row, 3, f"{percentage:.1f}%")

                                # Ghi chú
                                if "2xx" in status_type:
                                    ws_summary.cell(row, 4, "Testcase passed")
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
                                    cell = ws_summary.cell(row, col)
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
                            ws_summary.column_dimensions['A'].use_container_width = 25
                            ws_summary.column_dimensions['B'].use_container_width = 15
                            ws_summary.column_dimensions['C'].use_container_width = 15
                            ws_summary.column_dimensions['D'].use_container_width = 35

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
                                    st.metric("Tổng testcase", total_cases)
                                with col2:
                                    st.metric("Pass", success_cases)
                                with col3:
                                    st.metric("Fail", fail_cases)

                                st.progress(success_rate / 100)
                                st.caption(
                                    f"Tỷ lệ thành công: {success_rate:.1f}%")

                        except Exception as e:
                            st.error(f"Lỗi khi tạo file Excel: {str(e)}")
                            import traceback
                            st.code(traceback.format_exc())

                else:
                    st.warning("Không tạo được báo cáo HTML.")

                st.success("✓ Đã chạy collection xong!")

            except Exception as e:
                st.error(f"Lỗi khi chạy Newman: {str(e)}")
                import traceback
                st.code(traceback.format_exc())

    # Nút tải Excel sau khi run
    if "tab2_excel_buffer" in st.session_state and st.session_state.tab2_excel_buffer:
        st.markdown("---")
        st.download_button(
            label="⬇️ TẢI FILE BÁO CÁO TESTCASE CHUYÊN NGHIỆP",
            data=st.session_state.tab2_excel_buffer,
            file_name=st.session_state.tab2_excel_filename,
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
            key="tab2_download_excel"
        )

    # # ====================== DEBUG REQUEST DETAILS ======================
    # st.markdown("---")
    # if st.button("🔍 Debug Request Details (xem dữ liệu trích xuất)", type="secondary", use_container_width=True, key="debug_details_tab2"):
    #     if "tab2_request_details" not in st.session_state or not st.session_state.tab2_request_details:
    #         st.warning(
    #             "Chưa có request details. Vui lòng chạy collection trước.")
    #     else:
    #         with st.spinner("Đang hiển thị request details..."):
    #             request_details = st.session_state.tab2_request_details

    #             st.subheader(f"Tổng quan: {len(request_details)} request")

    #             # Hiển thị dạng bảng đơn giản
    #             summary_data = []
    #             for req in request_details[:10]:  # Chỉ hiển thị 10 request đầu
    #                 summary_data.append({
    #                     "STT": req["index"] + 1,
    #                     "Tên Request": req["request_name"],
    #                     "Status": req["actual_status"],
    #                     "Request Body (rút gọn)": req["request_body"][:100] + "..." if len(req["request_body"]) > 100 else req["request_body"],
    #                     "Response Body (rút gọn)": req["response_body"][:100] + "..." if len(req["response_body"]) > 100 else req["response_body"]
    #                 })

    #             if summary_data:
    #                 st.dataframe(pd.DataFrame(summary_data))

    #             # Hiển thị chi tiết của request đầu tiên
    #             if request_details:
    #                 st.subheader("Chi tiết Request đầu tiên")
    #                 first_req = request_details[0]

    #                 col1, col2 = st.columns(2)
    #                 with col1:
    #                     st.metric("Request Name", first_req["request_name"])
    #                 with col2:
    #                     st.metric("Status Code", first_req["actual_status"])

    #                 with st.expander("Request Headers", expanded=False):
    #                     try:
    #                         headers_json = json.loads(
    #                             first_req["request_headers"])
    #                         st.json(headers_json)
    #                     except:
    #                         st.code(first_req["request_headers"])

    #                 with st.expander("Request Body", expanded=False):
    #                     try:
    #                         body_json = json.loads(first_req["request_body"])
    #                         st.json(body_json)
    #                     except:
    #                         st.code(first_req["request_body"])

    #             with st.expander("Response Body", expanded=False):
    #                 try:
    #                     resp_json = json.loads(first_req["response_body"])
    #                     st.json(resp_json)
    #                 except:
    #                     st.code(first_req["response_body"])

    # ====================== TẠO COLLECTION SELF-HEALED ======================
    # [Phần này giữ nguyên, chỉ thêm tham chiếu đến tab2_actual_map]
    if st.session_state.get("tab2_actual_map"):
        st.markdown("### Tạo Collection Self-Healing (Dùng actual từ run mới)")

        fix_key = f"fix_collection_btn_{st.session_state.get('editor_version', 0)}"

        if st.button("Tạo & Tải Collection Đã Sửa", type="primary", use_container_width=True, key=fix_key):
            if "generated_testcases" not in st.session_state or not st.session_state.generated_testcases:
                st.error("Chưa có testcase gốc nào! Vui lòng sinh testcase trước.")
                st.stop()

            actual_map = st.session_state.get("tab2_actual_map", {})
            if not actual_map:
                st.error("Không có actual responses. Hãy chạy collection lại.")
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

    # # ====================== DEBUG MAPPING (giống tab3) ======================
    # st.markdown("---")
    # if st.button("🔍 Debug Mapping (kiểm tra actual match đúng chưa)", type="secondary", use_container_width=True, key="debug_mapping_tab2"):
    #     if "tab2_actual_map" not in st.session_state or not st.session_state.tab2_actual_map:
    #         st.warning("Chưa có actual map. Vui lòng chạy collection trước.")
    #     else:
    #         with st.spinner("Đang debug mapping..."):
    #             actual_map = st.session_state.tab2_actual_map
    #             testcases = st.session_state.generated_testcases if st.session_state.get(
    #                 "generated_testcases") else []

    #             # 1. Tổng quan
    #             st.subheader("Tổng quan mapping")
    #             st.write(f"→ Tổng response mapped: **{len(actual_map)}**")
    #             st.write(f"→ Tổng testcase từ AI: **{len(testcases)}**")

    #             # 2. 10 response đầu
    #             st.subheader("10 response đầu (index 0-9)")
    #             debug_list = []
    #             for idx in range(min(10, len(actual_map))):
    #                 data = actual_map[idx]
    #                 debug_list.append({
    #                     "TC Index": idx,
    #                     "Request Name": data.get("request_name", "Unknown"),
    #                     "Status": data.get("status", "N/A"),
    #                     "Body (short)": data.get("body", "")[:200] + "..." if len(data.get("body", "")) > 200 else data.get("body", "")
    #                 })
    #             debug_df = pd.DataFrame(debug_list)
    #             st.dataframe(debug_df)

    #             # 3. So sánh với testcases
    #             if testcases:
    #                 st.subheader("So sánh với testcases (5 dòng đầu)")
    #                 compare_list = []
    #                 for i, tc in enumerate(testcases[:5]):
    #                     actual = actual_map.get(
    #                         i, {"status": "N/A", "body": "N/A"})
    #                     compare_list.append({
    #                         "STT": i + 1,
    #                         "TC Name": tc.get("name", f"Testcase {i+1}"),
    #                         "Mapped?": i in actual_map,
    #                         "Expected Status": tc.get("expected_status", 200),
    #                         "Actual Status": actual.get("status", "N/A"),
    #                         "Match?": "✅" if str(tc.get("expected_status", 200)) == str(actual.get("status", "N/A")) else "❌"
    #                     })
    #                 compare_df = pd.DataFrame(compare_list)
    #                 st.dataframe(compare_df.style.apply(lambda row: [
    #                     'background: #d4edda' if row["Mapped?"] else 'background: #f8d7da'], axis=1))

    #                 if len(actual_map) < len(testcases):
    #                     st.warning(
    #                         f"⚠️ Chỉ map được {len(actual_map)}/{len(testcases)} request → thiếu response.")
    #                 elif len(actual_map) > len(testcases):
    #                     st.warning(
    #                         f"⚠️ Map nhiều hơn testcases ({len(actual_map)} > {len(testcases)}) → request thừa.")
    #                 else:
    #                     st.success("✅ Số lượng match hoàn hảo!")

    # ====================== CẤU HÌNH THỦ CÔNG & GENERATE SCRIPT ======================
    st.subheader("Cấu hình thủ công & Generate Postman Script")
    body_raw_dummy = st.session_state.editor.get("body_raw", "")
    row_dummy = {"body": body_raw_dummy}
    render_dynamic_config(row_dummy, body_raw_dummy,
                          "json", "cURL", pd.DataFrame())
    render_assertion_ui(row_dummy, st.session_state.get(
        "curl_response_json"), 200, prefix="curl")
    pre_script = generate_pre_request_script(
        row_dummy, st.session_state.dynamic_configs, st.session_state.header_configs)
    if "let body =" in pre_script or "pm.request.headers.upsert" in pre_script:
        st.markdown("### Pre-request Script")
        st.code(pre_script, language="javascript")
        st.download_button("⬇️ Tải Pre-request Script", pre_script,
                           file_name="pre_request_curl.js", mime="text/javascript")
    else:
        st.info("Chưa có giá trị động nào được cấu hình → Pre-request Script trống")
    assertions_current = st.session_state.get("assertions_curl", {})
    if assertions_current:
        test_script = generate_postman_test(
            assertions_current, st.session_state.get("selected_status_curl", 200))
        st.markdown("### Test Script")
        st.code(test_script, language="javascript")
        st.download_button("⬇️ Tải Test Script", test_script,
                           file_name="test_curl.js", mime="text/javascript")
    else:
        st.info("Chưa có assertion nào → Test Script trống")
# ────────────────────────────────────────────────
#          TAB 3: Run & Heal Uploaded Collection
# ────────────────────────────────────────────────
with tab3:
    st.header("Run & Self-Heal Postman Collection (từ file upload)")

    st.markdown(
        "Upload file **Postman Collection JSON** (.json) để chạy với Newman và tự động heal dựa trên actual responses thực tế. "
        "Mapping: chỉ lấy card có title 'Response Body' → gán tc_index từ 0 (TC1 match Response Body đầu tiên)."
    )

    uploaded_coll_file = st.file_uploader(
        "Chọn file Collection JSON",
        type=["json"],
        accept_multiple_files=False,
        key="tab3_uploader"
    )

    current_coll_json = None
    current_coll_name = "Unknown"

    if uploaded_coll_file is not None:
        try:
            coll_bytes = uploaded_coll_file.read()
            current_coll_json = coll_bytes.decode("utf-8")

            coll_data = json.loads(current_coll_json)

            if "info" not in coll_data or "item" not in coll_data:
                st.error(
                    "File không phải là Postman Collection hợp lệ (thiếu 'info' hoặc 'item').")
                current_coll_json = None
            else:
                current_coll_name = coll_data.get(
                    "info", {}).get("name", "Unnamed Collection")
                item_count = 0
                if isinstance(coll_data["item"], list):
                    for it in coll_data["item"]:
                        if "item" in it:
                            item_count += len(it["item"])
                        else:
                            item_count += 1
                st.success(
                    f"Đã upload thành công: **{current_coll_name}** ({item_count} request)")
                st.session_state.tab3_collection_json = current_coll_json
                st.session_state.tab3_collection_name = current_coll_name

        except UnicodeDecodeError:
            st.error("File không phải UTF-8. Vui lòng kiểm tra encoding.")
            current_coll_json = None
        except json.JSONDecodeError:
            st.error(
                "File JSON không hợp lệ (parse lỗi). Vui lòng kiểm tra định dạng.")
            current_coll_json = None
        except Exception as e:
            st.error(f"Không đọc được file JSON: {str(e)}")
            current_coll_json = None

    elif "tab3_collection_json" in st.session_state:
        current_coll_json = st.session_state.tab3_collection_json
        current_coll_name = st.session_state.get(
            "tab3_collection_name", "Unnamed Collection")
        st.info(
            f"Đang dùng collection đã upload trước: **{current_coll_name}**")

    if not current_coll_json:
        st.info("Vui lòng upload file collection trước.")
    else:
        if st.button("▶️ Run Collection với Newman", type="primary", use_container_width=True, key="tab3_run_btn"):
            with st.spinner("Đang chạy Newman (có thể mất vài giây)..."):
                try:
                    if "tab3_temp_dir" not in st.session_state:
                        st.session_state.tab3_temp_dir = tempfile.mkdtemp(
                            prefix="newman_tab3_")

                    tmp_dir = st.session_state.tab3_temp_dir
                    coll_path = os.path.join(
                        tmp_dir, "uploaded_collection.json")
                    json_rep_path = os.path.join(tmp_dir, "newman_report.json")
                    html_rep_path = os.path.join(tmp_dir, "report.html")

                    with open(coll_path, "w", encoding="utf-8") as f:
                        f.write(current_coll_json)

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

                    if result.stdout:
                        with st.expander("Newman CLI Output"):
                            st.code(result.stdout, "bash")

                    if result.stderr:
                        with st.expander("Warnings / Errors"):
                            st.code(result.stderr, "bash")

                    st.info(f"📂 Thư mục tạm (không tự xóa): **{tmp_dir}**")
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
                            soup = BeautifulSoup(html_content, 'html.parser')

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

                                badge = card.find('span', class_='badge')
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
                                "collection_name": current_coll_name,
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

                        # # ─── TẠO EXCEL TỪ ACTUAL ────────────────────────────────
                        # with st.spinner("Tạo file Excel từ actual responses..."):
                        #     try:
                        #         wb = Workbook()
                        #         ws_cover = wb.active
                        #         ws_cover.title = "Cover"

                        #         title_font = Font(
                        #             name='Calibri', size=20, bold=True, color="1F4E78")
                        #         subtitle_font = Font(
                        #             name='Calibri', size=14, bold=True)
                        #         normal_font = Font(name='Calibri', size=11)

                        #         ws_cover['A2'] = "BÁO CÁO ACTUAL RESPONSES & HEALING"
                        #         ws_cover['A2'].font = title_font
                        #         ws_cover.merge_cells('A2:J2')
                        #         ws_cover['A2'].alignment = Alignment(
                        #             horizontal="center", vertical="center")

                        #         ws_cover['A4'] = "Collection:"
                        #         ws_cover['B4'] = current_coll_name
                        #         ws_cover['A5'] = "Ngày chạy:"
                        #         ws_cover['B5'] = datetime.now().strftime(
                        #             "%d/%m/%Y %H:%M")

                        #         coll = json.loads(current_coll_json)
                        #         testcases = []

                        #         def extract_requests(items_list, parent_name=""):
                        #             for item in items_list:
                        #                 if "item" in item:
                        #                     folder_name = item.get(
                        #                         "name", "Folder")
                        #                     extract_requests(
                        #                         item["item"], f"{parent_name} > {folder_name}" if parent_name else folder_name)
                        #                     continue
                        #                 if "request" not in item:
                        #                     continue
                        #                 request = item["request"]
                        #                 name = item.get("name", "Unnamed")
                        #                 tc_type = "Unknown"
                        #                 if "Positive" in name:
                        #                     tc_type = "Positive"
                        #                 elif "Validation" in name or "Invalid" in name:
                        #                     tc_type = "Validation"
                        #                 elif "Negative" in name:
                        #                     tc_type = "Negative"
                        #                 elif "Edge" in name:
                        #                     tc_type = "Edge"
                        #                 priority = "Medium"
                        #                 if "High" in name:
                        #                     priority = "High"
                        #                 elif "Low" in name:
                        #                     priority = "Low"

                        #                 headers_raw = request.get("header", [])
                        #                 headers_str = json.dumps(
                        #                     {h["key"]: h["value"] for h in headers_raw if "key" in h and "value" in h}, ensure_ascii=False, indent=2) if headers_raw else "-"

                        #                 body_request = "-"
                        #                 if "body" in request:
                        #                     body_mode = request["body"].get(
                        #                         "mode")
                        #                     if body_mode == "raw" and "raw" in request["body"]:
                        #                         body_request = request["body"]["raw"]
                        #                     elif body_mode == "formdata":
                        #                         formdata = request["body"].get(
                        #                             "formdata", [])
                        #                         body_request = json.dumps(
                        #                             {fd["key"]: fd["value"] for fd in formdata if "key" in fd}, ensure_ascii=False, indent=2)
                        #                     elif body_mode == "urlencoded":
                        #                         urlencoded = request["body"].get(
                        #                             "urlencoded", [])
                        #                         body_request = json.dumps(
                        #                             {ue["key"]: ue["value"] for ue in urlencoded if "key" in ue}, ensure_ascii=False, indent=2)

                        #                 testcases.append({
                        #                     "index": len(testcases),
                        #                     "name": name,
                        #                     "type": tc_type,
                        #                     "priority": priority,
                        #                     "description": item.get("description", name),
                        #                     "method": request.get("method", "GET"),
                        #                     "endpoint": request.get("url", {}).get("raw", ""),
                        #                     "headers": headers_str,
                        #                     "body": body_request,
                        #                     "expected_status_orig": 200,
                        #                     "expected_body_orig": "{}"
                        #                 })

                        #         extract_requests(coll.get("item", []))

                        #         ws_cover['A6'] = "Số request:"
                        #         ws_cover['B6'] = len(testcases)

                        #         for row in range(4, 7):
                        #             ws_cover[f'A{row}'].font = subtitle_font
                        #             ws_cover[f'B{row}'].font = normal_font

                        #         ws_tc = wb.create_sheet(
                        #             "Actual vs Expected", 1)

                        #         headers = [
                        #             "STT", "Loại", "Priority", "Tên Request", "Method", "Endpoint",
                        #             "Headers", "Body Request",
                        #             "Expected Status (gốc)", "Actual Status", "Status Match?",
                        #             "Expected Body (gốc)", "Actual Body"
                        #         ]

                        #         for col_num, header in enumerate(headers, 1):
                        #             cell = ws_tc.cell(1, col_num, header)
                        #             cell.font = Font(bold=True, color="FFFFFF")
                        #             cell.fill = PatternFill(
                        #                 "solid", start_color="4F81BD")
                        #             cell.alignment = Alignment(
                        #                 horizontal="center", wrap_text=True)

                        #         actual_map = st.session_state.tab3_actual_map

                        #         for i, tc in enumerate(testcases):
                        #             actual = actual_map.get(i, {
                        #                 "status": "N/A",
                        #                 "body": "- (Không có response thực tế)"
                        #             })

                        #             status_match = "✅" if str(tc["expected_status_orig"]) == str(
                        #                 actual["status"]) else "❌"
                        #             row_data = [
                        #                 i + 1,
                        #                 tc["type"],
                        #                 tc["priority"],
                        #                 tc["name"],
                        #                 tc["method"],
                        #                 tc["endpoint"],
                        #                 tc["headers"],
                        #                 tc["body"],
                        #                 tc["expected_status_orig"],
                        #                 actual["status"],
                        #                 status_match,
                        #                 tc["expected_body_orig"],
                        #                 actual["body"]
                        #             ]

                        #             for col_idx, value in enumerate(row_data, 1):
                        #                 cell = ws_tc.cell(
                        #                     i + 2, col_idx, value)
                        #                 cell.alignment = Alignment(
                        #                     wrap_text=True, vertical="top")

                        #                 if col_idx == 11:  # Status Match?
                        #                     if status_match == "❌":
                        #                         cell.fill = PatternFill(
                        #                             "solid", start_color="FFC7CE")
                        #                     else:
                        #                         cell.fill = PatternFill(
                        #                             "solid", start_color="C6EFCE")

                        #                 if col_idx == 13 and actual["body"] != tc["expected_body_orig"]:
                        #                     cell.fill = PatternFill(
                        #                         "solid", start_color="FFE599")

                        #         col_use_container_widths = [6, 15, 12, 40, 10,
                        #                       60, 40, 40, 18, 15, 15, 50, 80]
                        #         for col, use_container_width in enumerate(col_use_container_widths, 1):
                        #             ws_tc.column_dimensions[get_column_letter(
                        #                 col)].use_container_width = use_container_width

                        #         ws_tc.freeze_panes = "A2"

                        #         excel_buffer = io.BytesIO()
                        #         wb.save(excel_buffer)
                        #         excel_buffer.seek(0)

                        #         st.session_state.tab3_excel_buffer = excel_buffer.read()
                        #         st.session_state.tab3_excel_filename = f"Actual_vs_Expected_{current_coll_name.replace(' ', '_')}_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"

                        #         st.success(
                        #             "✅ File Excel Actual vs Expected đã sẵn sàng! Kéo xuống dưới để tải.")

                        #     except Exception as e:
                        #         st.error(f"Lỗi khi tạo file Excel: {str(e)}")
                        #         import traceback
                        #         st.code(traceback.format_exc())

                except Exception as e:
                    st.error(
                        f"Lỗi khi chạy Newman hoặc parse report: {str(e)}")
                    import traceback
                    st.code(traceback.format_exc())

        # Nút tải Excel
        # if "tab3_excel_buffer" in st.session_state and st.session_state.tab3_excel_buffer:
        #     st.markdown("---")
        #     st.download_button(
        #         label="⬇️ TẢI FILE EXCEL ACTUAL VS EXPECTED",
        #         data=st.session_state.tab3_excel_buffer,
        #         file_name=st.session_state.tab3_excel_filename,
        #         mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        #         use_container_width=True,
        #         key="tab3_download_excel_run"
        #     )

        # ─── NÚT DEBUG MAPPING ───────────────────────────────────────────────────────
        # st.markdown("---")
        # if st.button("🔍 Debug Mapping (kiểm tra actual match đúng chưa)", type="secondary", use_container_width=True, key="debug_mapping_btn"):
        #     if "tab3_actual_map" not in st.session_state or not st.session_state.tab3_actual_map:
        #         st.warning(
        #             "Chưa có actual map. Vui lòng chạy collection trước.")
        #     else:
        #         with st.spinner("Đang debug mapping..."):
        #             actual_map = st.session_state.tab3_actual_map
        #             debug_data = []

        #             # 1. Tổng quan
        #             st.subheader("Tổng quan mapping")
        #             st.write(f"→ Tổng response mapped: **{len(actual_map)}**")
        #             if 'testcases' in locals() and testcases:
        #                 st.write(
        #                     f"→ Tổng testcase từ collection: **{len(testcases)}**")

        #             # 2. 10 response đầu
        #             st.subheader("10 response đầu (index 0-9)")
        #             debug_list = []
        #             for idx in range(min(100, len(actual_map))):
        #                 data = actual_map[idx]
        #                 debug_list.append({
        #                     "TC Index": idx,
        #                     "Request Name": data.get("request_name", "Unknown"),
        #                     "Status": data["status"],
        #                     "Body (short)": data["body"][:200] + "..." if len(data["body"]) > 200 else data["body"]
        #                 })
        #             debug_df = pd.DataFrame(debug_list)
        #             st.dataframe(debug_df)

        #             # 3. So sánh với testcases (5 dòng đầu)
        #             if 'testcases' in locals() and testcases:
        #                 st.subheader("So sánh với testcases (5 dòng đầu)")
        #                 compare_list = []
        #                 for i, tc in enumerate(testcases[:5]):
        #                     actual = actual_map.get(
        #                         i, {"status": "N/A", "body": "N/A"})
        #                     compare_list.append({
        #                         "STT": i + 1,
        #                         "TC Name": tc["name"],
        #                         "Mapped?": i in actual_map,
        #                         "Actual Status": actual["status"],
        #                         "Actual Body (short)": actual["body"][:100] + "..." if len(actual["body"]) > 100 else actual["body"]
        #                     })
        #                 compare_df = pd.DataFrame(compare_list)
        #                 st.dataframe(compare_df.style.apply(lambda row: [
        #                              'background: #d4edda' if row["Mapped?"] else 'background: #f8d7da'], axis=1))

        #                 if len(actual_map) < len(testcases):
        #                     st.warning(
        #                         f"⚠️ Chỉ map được {len(actual_map)}/{len(testcases)} request → thiếu response.")
        #                 elif len(actual_map) > len(testcases):
        #                     st.warning(
        #                         f"⚠️ Map nhiều hơn testcases ({len(actual_map)} > {len(testcases)}) → request thừa.")
        #                 else:
        #                     st.success("✅ Số lượng match hoàn hảo!")

        #             # Log console chi tiết
        #             print("=== DEBUG MAPPING ===")
        #             print(f"Total mapped: {len(actual_map)}")
        #             for idx in range(min(10, len(actual_map))):
        #                 data = actual_map[idx]
        #                 print(
        #                     f"TC {idx}: {data.get('request_name', 'Unknown')} - Status {data['status']} - Body: {data['body'][:100]}...")
        #             print("====================")

        st.markdown("---")

        # ─── SELF-HEAL (chỉ heal assertion fail) ────────────────────────────────
        if st.button("🛠️ Self-Heal: Cập nhật assertion cho request fail (pass < 100%)", type="primary", use_container_width=True, key="tab3_heal_v2"):
            if "tab3_actual_map" not in st.session_state:
                st.error("Chưa có actual map. Vui lòng chạy collection trước.")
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
                                actual_body_json = json.loads(actual_body)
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

                    file_name = f"HEALED_{current_coll_name.replace(' ', '_')}_{heal_ctx['healed']}_updated.json"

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
