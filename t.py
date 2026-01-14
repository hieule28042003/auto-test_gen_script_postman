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
    if st.button("⬇️ Export AI Testcases - Báo cáo Chuyên nghiệp", key="export_professional_report_btn"):
        with st.spinner("Đang tạo báo cáo testcase chuyên nghiệp..."):
            wb = Workbook()
            ws_cover = wb.active
            ws_cover.title = "Cover"

            # ─── SHEET COVER ────────────────────────────────────────
            title_font = Font(name='Calibri', size=20,
                              bold=True, color="1F4E78")
            subtitle_font = Font(name='Calibri', size=14, bold=True)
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
            ws_cover['B5'] = datetime.now().strftime("%d/%m/%Y %H:%M")
            ws_cover['A6'] = "Người tạo:"
            ws_cover['B6'] = "Phạm Minh Đức"
            ws_cover['A7'] = "Số lượng testcase:"
            ws_cover['B7'] = len(st.session_state.generated_testcases)

            for row in range(4, 8):
                ws_cover[f'A{row}'].font = subtitle_font
                ws_cover[f'B{row}'].font = normal_font

            ws_cover.column_dimensions['A'].width = 20
            ws_cover.column_dimensions['B'].width = 60

            # ─── SHEET SUMMARY ──────────────────────────────────────
            ws_summary = wb.create_sheet("Summary", 1)

            ws_summary['A1'] = "THỐNG KÊ TESTCASE"
            ws_summary['A1'].font = Font(bold=True, size=16, color="1F4E78")
            ws_summary.merge_cells('A1:D1')
            ws_summary['A1'].alignment = Alignment(horizontal="center")

            headers_summary = ["Loại Testcase",
                               "Số lượng", "Tỷ lệ (%)", "Mô tả ngắn"]
            for col, h in enumerate(headers_summary, 1):
                cell = ws_summary.cell(3, col, h)
                cell.font = Font(bold=True)
                cell.fill = PatternFill("solid", start_color="D9EAD3")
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
            tab = Table(displayName="SummaryTable", ref=f"A3:D{row-1}")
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
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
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
                                start_color="C6EFCE", fill_type="solid")
                        elif 400 <= value < 500:
                            cell.fill = PatternFill(
                                start_color="FFC7CE", fill_type="solid")
                        else:
                            cell.fill = PatternFill(
                                start_color="FFD966", fill_type="solid")

            # Tự động width + freeze
            col_widths = [6, 10, 25, 12, 10, 45, 8, 50, 30, 50, 12, 50]
            for col, width in enumerate(col_widths, 1):
                ws_tc.column_dimensions[get_column_letter(col)].width = width

            ws_tc.freeze_panes = "A2"

            # Thêm Table style cho dễ filter
            tab_ref = f"A1:L{len(st.session_state.generated_testcases)+1}"
            tab_tc = Table(displayName="TestcasesTable", ref=tab_ref)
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
                with tempfile.TemporaryDirectory() as tmp_dir:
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

                    if os.path.exists(html_report_path):
                        with open(html_report_path, "r", encoding="utf-8") as f:
                            html_content = f.read()
                        st.session_state.html_report_content = html_content

                        st.markdown(
                            "### 📊 Báo cáo chi tiết Newman (htmlextra)")
                        st.components.v1.html(
                            html_content, height=1000, scrolling=True)

                        # Tự động parse và lưu file actual tạm
                        with st.spinner("Tự động trích xuất và lưu actual responses tạm..."):
                            soup = BeautifulSoup(html_content, 'html.parser')
                            code_tags = soup.find_all(
                                'code', class_='prettyPrint')

                            actual_responses = {
                                "collection_name": "Unknown",
                                "run_time": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "items": []
                            }

                            title_tag = soup.find('title') or soup.find(
                                'h1') or soup.find('h2')
                            if title_tag:
                                actual_responses["collection_name"] = title_tag.get_text(
                                    strip=True)

                            request_index = 0
                            for code_tag in code_tags:
                                body_text = code_tag.get_text(
                                    strip=False).strip()
                                try:
                                    body_json = json.loads(body_text)
                                except json.JSONDecodeError:
                                    body_json = {"raw_text": body_text}

                                parent = code_tag.find_parent(
                                    'div', class_='card-body')
                                request_name = "Response Body"
                                if parent:
                                    title = parent.find(
                                        'h5', class_='card-title')
                                    if title:
                                        request_name = title.get_text(
                                            strip=True)

                                actual_responses["items"].append({
                                    "request_name": request_name,
                                    "index": request_index,
                                    "response_body": body_json
                                })
                                request_index += 1

                            if actual_responses["items"]:
                                temp_dir = tempfile.gettempdir()
                                temp_filename = f"actual_responses_temp_{int(time.time())}.json"
                                temp_path = os.path.join(
                                    temp_dir, temp_filename)

                                with open(temp_path, "w", encoding="utf-8") as f:
                                    json.dump(actual_responses, f,
                                              indent=2, ensure_ascii=False)

                                st.session_state.actual_responses_temp_path = temp_path
                                st.success(
                                    f"Đã tự động lưu actual responses tạm: **{temp_filename}** ({len(actual_responses['items'])} items)")

                            else:
                                st.warning(
                                    "Không trích xuất được response từ HTML.")

                    else:
                        st.warning("Không tạo được báo cáo HTML.")

                    st.success("✓ Đã chạy collection xong!")

            except Exception as e:
                st.error(f"Lỗi khi chạy Newman: {str(e)}")
                import traceback
                st.code(traceback.format_exc())

    # ====================== TẠO COLLECTION SELF-HEALED ======================
    if st.session_state.get("actual_responses_temp_path"):
        st.markdown("### Tạo Collection Self-Healing (Dùng actual từ file tạm)")

        fix_key = f"fix_collection_btn_{st.session_state.get('editor_version', 0)}"

        if st.button("Tạo & Tải Collection Đã Sửa", type="primary", use_container_width=True, key=fix_key):
            if "generated_testcases" not in st.session_state or not st.session_state.generated_testcases:
                st.error("Chưa có testcase gốc nào! Vui lòng sinh testcase trước.")
                st.stop()

            temp_path = st.session_state.get("actual_responses_temp_path")
            if not temp_path or not os.path.exists(temp_path):
                st.error(
                    "Không tìm thấy file actual tạm. Hãy chạy collection lại.")
                st.stop()

            with st.spinner("Đang sửa bằng actual từ file tạm..."):
                try:
                    with open(temp_path, "r", encoding="utf-8") as f:
                        actual_data = json.load(f)

                    actual_responses_list = []
                    for item in actual_data.get("items", []):
                        if "Response Body" in item.get("request_name", ""):
                            body = item.get("response_body", {})
                            # Suy luận status từ body để xử lý 401, 500, 502
                            msg_code = (body.get("message", [{}])[
                                        0] or {}).get("code", "")
                            if "UNAUTHORIZED" in msg_code.upper() or "TOKEN" in msg_code.upper():
                                status = 401
                            elif "INTERNAL" in msg_code.upper() or "SERVER_ERROR" in msg_code.upper():
                                status = 500
                            elif "BAD_GATEWAY" in msg_code.upper() or "502" in str(body):
                                status = 502
                            elif "SUCCESS" in msg_code:
                                status = 200
                            else:
                                status = 400  # fallback
                            actual_responses_list.append(
                                {"status": status, "body": body})

                    if not actual_responses_list:
                        st.error("File tạm không có response body nào.")
                        st.stop()

                    st.info(
                        f"Đọc từ file tạm: **{len(actual_responses_list)}** actual responses")

                    # Heal theo thứ tự
                    fixed_testcases = []
                    healed_count = 0

                    for idx, tc in enumerate(st.session_state.generated_testcases):
                        tc_copy = tc.copy()
                        if idx < len(actual_responses_list):
                            real = actual_responses_list[idx]
                            tc_copy["expected_status"] = real["status"]
                            tc_copy["expected_body"] = real["body"]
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

                    file_name = f"SELF_HEALED_{st.session_state.editor['method']}_warehouse_create_{len(fixed_testcases)}_healed.json"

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
        "File report.html và actual responses sẽ được lưu vào thư mục Temp để mở trực tiếp theo dõi."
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
            current_coll_json = uploaded_coll_file.read().decode("utf-8")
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
        # Nút Run luôn hiển thị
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

                        # Parse pass % và assertion details (giữ nguyên)
                        with st.spinner("Đang trích xuất tỉ lệ pass và chi tiết assertion..."):
                            soup = BeautifulSoup(html_content, 'html.parser')
                            pass_dict = {}
                            assertion_details = {}

                            cards = soup.find_all("div", class_="card")
                            for card in cards:
                                header = card.find("div", class_="card-header")
                                if not header:
                                    continue
                                a_tag = header.find("a")
                                if not a_tag:
                                    continue
                                raw_name = a_tag.get_text(strip=True)
                                if "Iteration" in raw_name:
                                    parts = raw_name.split(" - ")
                                    raw_name = " - ".join(parts[2:]).strip() if len(
                                        parts) >= 3 else parts[1].strip()
                                clean_name = raw_name.strip()
                                if not clean_name:
                                    continue

                                percent_tag = card.find(
                                    'h5', attrs={'style': lambda s: s and 'padding-top:5px;' in s})
                                if percent_tag:
                                    strong = percent_tag.find('strong')
                                    if strong:
                                        pct_text = strong.get_text(
                                            strip=True).replace('%', '').strip()
                                        try:
                                            pct = float(pct_text)
                                            pass_dict[clean_name] = pct
                                        except:
                                            pass

                                table = card.find('table', class_='datatable')
                                if table:
                                    tfoot = table.find('tfoot')
                                    if tfoot:
                                        tds = tfoot.find_all('td')
                                        if len(tds) >= 4:
                                            try:
                                                passed = int(
                                                    tds[1].get_text(strip=True))
                                                failed = int(
                                                    tds[2].get_text(strip=True))
                                                skipped = int(
                                                    tds[3].get_text(strip=True))
                                                total = passed + failed + skipped
                                                assertion_details[clean_name] = {
                                                    "passed": passed, "failed": failed, "skipped": skipped, "total": total
                                                }
                                            except:
                                                pass

                            st.session_state.tab3_pass_dict = pass_dict
                            st.session_state.tab3_assertion_details = assertion_details

                            if pass_dict:
                                pass_data = [{"Request Name": name, "Pass %": pct}
                                             for name, pct in pass_dict.items()]
                                df_pass = pd.DataFrame(pass_data)
                                st.subheader(
                                    "📊 Tỉ lệ Pass Assertion từng Request")
                                st.dataframe(df_pass.style.format(
                                    {"Pass %": "{:.1f} %"}))
                                valid_pcts = df_pass["Pass %"].dropna()
                                if not valid_pcts.empty:
                                    st.metric("Trung bình Pass",
                                              f"{valid_pcts.mean():.1f} %")

                            if assertion_details:
                                detail_data = [{"Request Name": name, "Passed": d["passed"], "Failed": d["failed"],
                                                "Skipped": d["skipped"], "Total": d["total"]} for name, d in assertion_details.items()]
                                df_detail = pd.DataFrame(detail_data)
                                st.subheader(
                                    "📊 Chi tiết Passed / Failed / Skipped từng Request")
                                st.dataframe(df_detail)

                        # Nút tải report.html
                        with open(html_rep_path, "rb") as f_html:
                            st.download_button(
                                label="Tải report.html về máy",
                                data=f_html,
                                file_name=f"newman_report_{int(time.time())}.html",
                                mime="text/html",
                                use_container_width=True
                            )

                    # Trích xuất actual responses
                    with st.spinner("Tự động trích xuất và lưu actual responses..."):
                        soup = BeautifulSoup(html_content, 'html.parser')
                        code_tags = soup.find_all('code', class_='prettyPrint')

                        actual_responses = {
                            "collection_name": current_coll_name,
                            "run_time": time.strftime("%Y-%m-%d %H:%M:%S"),
                            "items": []
                        }

                        title_tag = soup.find('title') or soup.find(
                            'h1') or soup.find('h2')
                        if title_tag:
                            actual_responses["collection_name"] = title_tag.get_text(
                                strip=True)

                        request_index = 0
                        for code_tag in code_tags:
                            body_text = code_tag.get_text(strip=False).strip()
                            try:
                                body_json = json.loads(body_text)
                            except json.JSONDecodeError:
                                body_json = {"raw_text": body_text}

                            parent = code_tag.find_parent(
                                'div', class_='card-body')
                            request_name = "Response Body"
                            if parent:
                                title = parent.find('h5', class_='card-title')
                                if title:
                                    request_name = title.get_text(strip=True)

                            actual_responses["items"].append({
                                "request_name": request_name,
                                "index": request_index,
                                "response_body": body_json
                            })
                            request_index += 1

                        if actual_responses["items"]:
                            actual_filename = f"actual_responses_tab3_{int(time.time())}.json"
                            actual_path = os.path.join(
                                tmp_dir, actual_filename)
                            with open(actual_path, "w", encoding="utf-8") as f:
                                json.dump(actual_responses, f,
                                          indent=2, ensure_ascii=False)

                            st.session_state.tab3_actual_temp_path = actual_path
                            st.success(
                                f"✅ Actual responses đã lưu tại: **{actual_path}** ({len(actual_responses['items'])} items)")

                            st.download_button(
                                label="Tải actual responses về máy",
                                data=json.dumps(
                                    actual_responses, indent=2, ensure_ascii=False).encode('utf-8'),
                                file_name=f"actual_{current_coll_name.replace(' ', '_')}.json",
                                mime="application/json",
                                use_container_width=True
                            )

                                                                # Tạo Excel ngay sau khi có actual responses
                            with st.spinner("Tạo file Excel từ actual responses..."):
                                try:
                                    wb = Workbook()
                                    ws_cover = wb.active
                                    ws_cover.title = "Cover"

                                    title_font = Font(name='Calibri', size=20, bold=True, color="1F4E78")
                                    subtitle_font = Font(name='Calibri', size=14, bold=True)
                                    normal_font = Font(name='Calibri', size=11)

                                    ws_cover['A2'] = "BÁO CÁO TESTCASE TỪ ACTUAL RESPONSES"
                                    ws_cover['A2'].font = title_font
                                    ws_cover.merge_cells('A2:J2')
                                    ws_cover['A2'].alignment = Alignment(horizontal="center", vertical="center")

                                    ws_cover['A4'] = "Collection:"
                                    ws_cover['B4'] = current_coll_name
                                    ws_cover['A5'] = "Ngày chạy:"
                                    ws_cover['B5'] = datetime.now().strftime("%d/%m/%Y %H:%M")
                                    ws_cover['A6'] = "Số request:"
                                    ws_cover['B6'] = len(testcases)  # dùng số request thực từ collection

                                    for row in range(4, 7):
                                        ws_cover[f'A{row}'].font = subtitle_font
                                        ws_cover[f'B{row}'].font = normal_font

                                    ws_tc = wb.create_sheet("Testcases", 1)

                                    headers = [
                                        "STT", "Loại", "Priority", "Mô tả", "Method", "Endpoint",
                                        "Headers", "Body", "Expected Status", "Expected Body"
                                    ]

                                    for col_num, header in enumerate(headers, 1):
                                        cell = ws_tc.cell(1, col_num, header)
                                        cell.font = Font(bold=True, color="FFFFFF")
                                        cell.fill = PatternFill("solid", start_color="4F81BD")
                                        cell.alignment = Alignment(horizontal="center", wrap_text=True)

                                    # Trích xuất testcases từ collection (giữ nguyên)
                                    coll = json.loads(current_coll_json)
                                    testcases = []

                                    def extract_requests(items_list, parent_name=""):
                                        for item in items_list:
                                            if "item" in item:
                                                folder_name = item.get("name", "Folder")
                                                extract_requests(item["item"], f"{parent_name} > {folder_name}" if parent_name else folder_name)
                                                continue
                                            if "request" not in item:
                                                continue

                                            request = item["request"]
                                            name = item.get("name", "Unnamed")
                                            tc_type = "Unknown"
                                            if "Positive" in name: tc_type = "Positive"
                                            elif "Validation" in name or "Invalid" in name: tc_type = "Validation"
                                            elif "Negative" in name: tc_type = "Negative"
                                            elif "Edge" in name: tc_type = "Edge"
                                            else: tc_type = "Other"

                                            priority = "Medium"
                                            if "High" in name: priority = "High"
                                            elif "Low" in name: priority = "Low"

                                            headers_raw = request.get("header", [])
                                            headers_str = json.dumps({h["key"]: h["value"] for h in headers_raw if "key" in h and "value" in h}, ensure_ascii=False, indent=2) if headers_raw else "-"

                                            body_request = "-"
                                            if "body" in request:
                                                body_mode = request["body"].get("mode")
                                                if body_mode == "raw" and "raw" in request["body"]:
                                                    body_request = request["body"]["raw"]
                                                elif body_mode == "formdata":
                                                    formdata = request["body"].get("formdata", [])
                                                    body_request = json.dumps({fd["key"]: fd["value"] for fd in formdata if "key" in fd}, ensure_ascii=False, indent=2)
                                                elif body_mode == "urlencoded":
                                                    urlencoded = request["body"].get("urlencoded", [])
                                                    body_request = json.dumps({ue["key"]: ue["value"] for ue in urlencoded if "key" in ue}, ensure_ascii=False, indent=2)

                                            testcases.append({
                                                "index": len(testcases),
                                                "name": name,
                                                "type": tc_type,
                                                "priority": priority,
                                                "description": item.get("description", name),
                                                "method": request.get("method", "GET"),
                                                "endpoint": request.get("url", {}).get("raw", ""),
                                                "headers": headers_str,
                                                "body": body_request
                                            })

                                    extract_requests(coll.get("item", []))

                                    # Lấy chỉ các Response Body theo thứ tự xuất hiện
                                    response_list = []
                                    for item in actual_responses["items"]:
                                        if item["request_name"] == "Response Body":
                                            body = item["response_body"]
                                            status = 200
                                            if isinstance(body, dict):
                                                if body.get("status", True):
                                                    status = 200
                                                else:
                                                    status = 400
                                                if "message" in body and body["message"]:
                                                    code = body["message"][0].get("code", "")
                                                    if "SUCCESS" in code:
                                                        status = 200
                                                    elif any(keyword in code for keyword in ["DUPLICATE", "EMPTY", "NOT_NULL", "INVALID"]):
                                                        status = 400
                                                    elif "UNAUTHORIZED" in code:
                                                        status = 401
                                                    elif "EXCEPTION_ERROR" in code:
                                                        status = 500
                                            response_list.append({
                                                "status": status,
                                                "body": json.dumps(body, ensure_ascii=False, indent=2) if isinstance(body, dict) else str(body)
                                            })

                                    # Gán actual vào testcases theo thứ tự (response_list[0] cho testcases[0], v.v.)
                                    for i, tc in enumerate(testcases, 1):
                                        actual = response_list[i-1] if i-1 < len(response_list) else {"status": "N/A", "body": "- (Không có response thực tế)"}

                                        row_data = [
                                            i,
                                            tc["type"],
                                            tc["priority"],
                                            tc["description"],
                                            tc["method"],
                                            tc["endpoint"],
                                            tc["headers"],
                                            tc["body"],
                                            actual["status"],
                                            actual["body"]
                                        ]
                                        for col_idx, value in enumerate(row_data, 1):
                                            cell = ws_tc.cell(i + 1, col_idx, value)
                                            cell.alignment = Alignment(wrap_text=True, vertical="top")

                                    col_widths = [6, 15, 12, 50, 10, 60, 40, 40, 18, 80]
                                    for col, width in enumerate(col_widths, 1):
                                        ws_tc.column_dimensions[get_column_letter(col)].width = width

                                    ws_tc.freeze_panes = "A2"

                                    excel_buffer = io.BytesIO()
                                    wb.save(excel_buffer)
                                    excel_buffer.seek(0)

                                    st.session_state.tab3_excel_buffer = excel_buffer.read()
                                    st.session_state.tab3_excel_filename = f"Testcase_ActualResponses_{current_coll_name.replace(' ', '_')}_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"

                                    st.success("✅ File Excel từ actual responses đã sẵn sàng! Kéo xuống dưới để tải.")

                                except Exception as e:
                                    st.error(f"Lỗi khi tạo file Excel: {str(e)}")
                                    import traceback
                                    st.code(traceback.format_exc())

                except Exception as e:
                    st.error(
                        f"Lỗi khi chạy Newman hoặc parse report: {str(e)}")
                    import traceback
                    st.code(traceback.format_exc())

        # Nút tải Excel (chỉ hiển thị nếu có buffer từ Run Collection)
        if "tab3_excel_buffer" in st.session_state and st.session_state.tab3_excel_buffer:
            st.markdown("---")
            st.download_button(
                label="⬇️ TẢI FILE EXCEL TỪ ACTUAL RESPONSES NGAY BÂY GIỜ",
                data=st.session_state.tab3_excel_buffer,
                file_name=st.session_state.tab3_excel_filename,
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
                key="tab3_download_excel_run"
            )
            st.info(
                "File đã sẵn sàng. Ấn nút trên để tải về máy. Nút này sẽ giữ nguyên sau rerun.")

        st.markdown("---")

        # ─── NÚT SELF-HEAL ────────────────────────────────────────────────────────────
        if st.button("🛠️ Self-Heal: Chỉ cập nhật assertion fail (pass < 100%)",
                     type="primary", use_container_width=True, key="tab3_heal_only_assertion_v15"):

            heal_success = False
            heal_ctx = {"heal": 0, "keep": 0, "rows": []}
            healed_testcases = []

            if "tab3_pass_dict" not in st.session_state or "tab3_assertion_details" not in st.session_state:
                st.error(
                    "Chưa có dữ liệu parse từ report. Vui lòng chạy Newman trước.")
            elif "tab3_actual_temp_path" not in st.session_state or not os.path.exists(st.session_state.tab3_actual_temp_path):
                st.error(
                    "Không tìm thấy file actual responses tạm. Hãy chạy collection lại.")
            else:
                with st.spinner("Đang heal assertion cho các request fail..."):
                    pass_dict = st.session_state.tab3_pass_dict
                    assertion_details = st.session_state.tab3_assertion_details

                    with open(st.session_state.tab3_actual_temp_path, "r", encoding="utf-8") as f:
                        actual_data = json.load(f)

                    actual_by_index = {
                        item.get("index", -1): item for item in actual_data.get("items", [])}

                    try:
                        original_coll = json.loads(
                            st.session_state.tab3_collection_json)
                    except:
                        st.error("Collection gốc không parse được.")
                    else:
                        healed_coll = original_coll.copy()

                        def process_items(items_list, index_counter=0):
                            for item in items_list:
                                if "item" in item:
                                    process_items(item["item"], index_counter)
                                    continue
                                if "request" not in item:
                                    continue

                                request_name = item.get(
                                    "name", f"Request {index_counter}")
                                clean_name = request_name.strip()
                                clean_name_lower = clean_name.lower()

                                pass_pct = None
                                detail = None
                                for key in pass_dict:
                                    if clean_name_lower in key.lower() or key.lower() in clean_name_lower:
                                        pass_pct = pass_dict[key]
                                        break
                                for key in assertion_details:
                                    if clean_name_lower in key.lower() or key.lower() in clean_name_lower:
                                        detail = assertion_details[key]
                                        break

                                actual_item = actual_by_index.get(
                                    index_counter)
                                actual_status = 200
                                actual_body = {}
                                if actual_item:
                                    actual_body = actual_item["response_body"]
                                    if isinstance(actual_body, dict):
                                        msg_code = (actual_body.get("message", [{}])[
                                                    0] or {}).get("code", "")
                                        if "UNAUTHORIZED" in msg_code.upper() or "TOKEN" in msg_code.upper():
                                            actual_status = 401
                                        elif "INTERNAL" in msg_code.upper() or "SERVER_ERROR" in msg_code.upper():
                                            actual_status = 500
                                        elif "BAD_GATEWAY" in msg_code.upper():
                                            actual_status = 502
                                        elif "SUCCESS" in msg_code.upper():
                                            actual_status = 200
                                        else:
                                            actual_status = 400

                                need_heal = False
                                if detail and detail.get("failed", 0) > 0:
                                    need_heal = True
                                elif pass_pct is not None and pass_pct < 100.0:
                                    need_heal = True

                                row = {
                                    "STT": index_counter + 1,
                                    "Name": request_name,
                                    "Passed": detail.get("passed", "N/A") if detail else "N/A",
                                    "Failed": detail.get("failed", "N/A") if detail else "N/A",
                                    "Skipped": detail.get("skipped", "N/A") if detail else "N/A",
                                    "Total Assertions": detail.get("total", "N/A") if detail else "N/A",
                                    "Pass %": f"{pass_pct:.1f} %" if pass_pct is not None else "N/A",
                                    "Healed": need_heal
                                }

                                if not need_heal:
                                    heal_ctx["keep"] += 1
                                    row["Decision"] = "PASS 100% hoặc không fail → Giữ nguyên"
                                else:
                                    heal_ctx["heal"] += 1
                                    row["Decision"] = f"FAIL → Heal assertion (status {actual_status})"

                                    new_test_script = f"""
pm.test("Status code is {actual_status}", function () {{
    pm.response.to.have.status({actual_status});
}});

pm.test("Response body matches expected", function () {{
    var jsonData = pm.response.json();
    pm.expect(jsonData).to.deep.equal({json.dumps(actual_body, ensure_ascii=False)});
}});
"""
                                    events = item.get("event", [])
                                    test_event_found = False
                                    for ev in events:
                                        if ev.get("listen") == "test":
                                            ev["script"]["exec"] = new_test_script.strip().split(
                                                "\n")
                                            test_event_found = True
                                            break
                                    if not test_event_found:
                                        events.append({
                                            "listen": "test",
                                            "script": {"type": "text/javascript", "exec": new_test_script.strip().split("\n")}
                                        })
                                    item["event"] = events

                                heal_ctx["rows"].append(row)
                                index_counter += 1
                            return index_counter

                        process_items(healed_coll.get("item", []))

                        heal_success = True

            if heal_success:
                total = heal_ctx["heal"] + heal_ctx["keep"]
                st.success(f"""
Heal assertion hoàn tất:
• Tổng request: {total}
• Giữ nguyên   : {heal_ctx["keep"]}
• Đã sửa       : {heal_ctx["heal"]}
""")

                with st.expander("Chi tiết heal assertion", expanded=True):
                    df = pd.DataFrame(heal_ctx["rows"])
                    st.dataframe(
                        df.style
                        .highlight_max(subset=["Pass %"], color="#d4edda")
                        .highlight_min(subset=["Pass %"], color="#f8d7da")
                        .map(lambda x: "background-color: #fff3cd" if "FAIL" in str(x) else "", subset=["Decision"])
                    )

                # Lưu collection healed
                healed_json = json.dumps(
                    healed_coll, indent=2, ensure_ascii=False)
                st.session_state.tab3_healed_collection_json = healed_json

                file_name_json = f"HEALED_ASSERTION_ONLY_FAIL_{current_coll_name.replace(' ', '_')}_{heal_ctx['heal']}_updated.json"

                st.download_button(
                    label=f"⬇️ Tải Collection Mới (chỉ heal assertion fail)",
                    data=healed_json,
                    file_name=file_name_json,
                    mime="application/json",
                    use_container_width=True,
                    key="download_healed_json"
                )

        st.balloons()
