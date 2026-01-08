import os
import subprocess as sp
import tempfile
import streamlit as st
import pandas as pd
import requests
import json
from urllib.parse import urlparse, parse_qs, urlencode

from components.utils import parse_curl_command, parse_headers, flatten_json, parse_body, resolve_ref
from components.generators import (
    generate_postman_collection,
    generate_pre_request_script,
    generate_postman_test,
    generate_advanced_testcases_with_ai,
    generate_postman_test_from_ai_case,
    generate_testcases_from_swagger,
    run_postman_collection
)
from components.ui import render_dynamic_config, render_assertion_ui, render_header_config

# ====================== KHỞI TẠO SESSION STATE MẶC ĐỊNH ======================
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
    "selected_status_curl": 200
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
# st.markdown("### 📂 Tự động detect service từ Swagger JSON")

current_dir = os.path.dirname(os.path.abspath(__file__))
json_files = [f for f in os.listdir(current_dir) if f.lower().endswith(
    '.json') and "collection" not in f.lower()]

if json_files:
    # st.info(f"🔍 Tìm thấy **{len(json_files)} service Swagger JSON** → Tool sẽ tự động chọn đúng service dựa trên URL bạn paste!")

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

# Hàm detect service chính xác nhất từ URL + method


def detect_swagger_for_endpoint(url, method="GET"):
    if not url or not st.session_state.all_swagger_files:
        return None, None

    parsed_url = urlparse(url)
    url_netloc = parsed_url.netloc.lower()
    url_path = parsed_url.path.lower()
    url_scheme = parsed_url.scheme.lower() or "https"

    all_swagger_items = list(st.session_state.all_swagger_files.items())

    # Trường hợp chỉ có 1 file → dùng luôn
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

    # Trường hợp nhiều file → match chính xác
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

        # OpenAPI 3: servers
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

        # Swagger 2 fallback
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

        # Bonus cực lớn nếu domain khớp
        if any(url_netloc == h or url_netloc.endswith("." + h) for h in base_hosts):
            score += 1000

        if url_scheme in base_schemes:
            score += 100

        # Normalize path
        normalized_path = url_path
        for bp in base_paths:
            if bp and normalized_path.startswith("/" + bp):
                normalized_path = normalized_path[len("/" + bp):]
                break

        path_matched = False
        for swagger_path in paths.keys():
            sp = swagger_path.lower().strip("/")
            if (normalized_path == "/" + sp or
                normalized_path.strip("/") == sp or
                    normalized_path.endswith("/" + sp)):
                score += 500
                if method.lower() in paths[swagger_path]:
                    score += 300
                path_matched = True
                break

        if not path_matched:
            common_segments = max(
                len(set(normalized_path.split("/")) &
                    set(p.lower().strip("/").split("/")))
                for p in paths.keys()
            )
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

tab1, tab2 = st.tabs(["Từ Excel", "Paste cURL"])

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

                kwargs = {
                    "method": method,
                    "url": endpoint,
                    "headers": headers,
                    "timeout": 15
                }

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

                pre_script = generate_pre_request_script(
                    row,
                    st.session_state.dynamic_configs,
                    st.session_state.header_configs,
                    save_to_collection=st.session_state.save_to_collection,
                    collection_var_name=st.session_state.collection_var_name
                )
                st.markdown("### Pre-request Script")
                st.code(pre_script, language="javascript")

                test_script = generate_postman_test(
                    assertions_current, st.session_state.get("selected_status_excel", 200))
                st.markdown("### Test Script")
                st.code(test_script, language="javascript")

# ==================== TAB 2: PASTE cURL + GEN AI ====================
with tab2:
    st.subheader("Paste cURL hoặc Chỉnh sửa Thủ công")

    # === HIỂN THỊ TRẠNG THÁI SWAGGER VÀ SCHEMA ĐẸP ===
    # if st.session_state.get("swagger_data"):
    #     st.success(f"🟢 **Đã load Swagger từ file: {st.session_state.swagger_file}** → AI sẽ dùng schema để sinh testcase chính xác hơn!")

    # with st.expander("🔍 Xem chi tiết Swagger Schema của endpoint này", expanded=True):
    #     swagger = st.session_state.swagger_data
    #     current_url = st.session_state.editor.get("url", "")
    #     current_path = urlparse(current_url).path.lower() if current_url else ""
    #     current_method = st.session_state.editor["method"].lower()

    #     found = False
    #     for path, methods in swagger.get("paths", {}).items():
    #         # Match path (hỗ trợ basePath khác nhau)
    #         if current_path == path.lower() or current_path.endswith(path.lower()):
    #             if current_method in [m.lower() for m in methods.keys()]:
    #                 operation = methods[current_method]
    #                 found = True

    #                 # Summary + Description
    #                 summary = operation.get("summary") or operation.get("description") or "Không có mô tả"
    #                 st.markdown(f"### 📋 **{summary}**")

    #                 # Parameters
    #                 parameters = operation.get("parameters", [])
    #                 if parameters:
    #                     st.markdown("#### ⚙️ Parameters")
    #                     for p in parameters:
    #                         req = " *(required)*" if p.get("required") else ""
    #                         schema_type = p.get("schema", {}).get("type", "any")
    #                         desc = p.get("description", "")
    #                         st.write(f"- `{p['name']}` **({p['in']}){req}** — `{schema_type}`: {desc}")

    #                 # Request Body
    #                 request_body = operation.get("requestBody")
    #                 if request_body:
    #                     st.markdown("#### 📤 Request Body")
    #                     content = request_body.get("content", {})
    #                     json_content = content.get("application/json") or content.get("*/*")
    #                     if json_content and json_content.get("schema"):
    #                         schema = json_content["schema"]
    #                         resolved_schema = resolve_ref(schema, swagger)  # ← RESOLVE $REF Ở ĐÂY
    #                         if resolved_schema:
    #                             st.json(resolved_schema, expanded=True)
    #                         else:
    #                             st.code(json.dumps(schema, indent=2, ensure_ascii=False), language="json")
    #                     else:
    #                         st.info("Có request body nhưng không có schema JSON chi tiết")

    #                 # Responses
    #                 st.markdown("#### 📥 Responses")
    #                 responses = operation.get("responses", {})
    #                 for code, resp in responses.items():
    #                     color = "🟢" if code.startswith("2") else "🟡" if code.startswith("3") else "🔴"
    #                     desc = resp.get("description", "No description")
    #                     with st.expander(f"{color} **{code}** — {desc}", expanded=(code in ["200", "201"])):
    #                         content = resp.get("content", {})
    #                         json_resp = content.get("application/json")
    #                         if json_resp and json_resp.get("schema"):
    #                             schema = json_resp["schema"]
    #                             resolved_schema = resolve_ref(schema, swagger)  # ← RESOLVE $REF
    #                             if resolved_schema:
    #                                 st.json(resolved_schema, expanded=False)
    #                             else:
    #                                 st.code(json.dumps(schema, indent=2, ensure_ascii=False), language="json")
    #                         else:
    #                             st.caption("Không có schema response chi tiết")

    #                 break

    #     if not found:
    #         st.warning("Không tìm thấy operation chính xác cho endpoint này trong Swagger. Có thể do basePath hoặc path template khác nhau.")
    #         st.caption("AI vẫn dùng toàn bộ schema của service để sinh testcase.")
    # elif st.session_state.all_swagger_files:
    #     st.info(f"🔍 Đang chờ chạy API để detect... (Có {len(st.session_state.all_swagger_files)} file Swagger sẵn sàng)")
    # else:
    #     st.info("🔵 Không có Swagger → AI sinh dựa trên request/response thực tế")

    # --------------------- Nút Clear Editor ---------------------
    if st.button("🗑️ Xóa dữ liệu cũ",  type="primary", key="clear_editor_btn"):
        st.session_state.editor = {
            "method": "GET",
            "url": "",
            "query_params": {},
            "headers": {},
            "body_type": "none",
            "body_formdata": {},
            "body_urlencoded": {},
            "body_raw": ""
        }
        keys_to_reset = ["assertions_curl", "selected_status_curl", "curl_response",
                         "curl_response_json", "response_status_code", "generated_testcases",
                         "formdata_types", "formdata_desc"]
        for key in keys_to_reset:
            if key in st.session_state:
                del st.session_state[key]
        st.session_state.editor_version += 1
        st.session_state.swagger_data = None
        st.session_state.swagger_file = None
        st.success("Đã xóa sạch editor và dữ liệu liên quan!")
        st.rerun()

    # --------------------- Paste cURL ---------------------
    curl_input = st.text_area(
        "## Paste cURL command vào đây (sau khi paste, ấn ra ngoài để tự động parse)",
        height=150,
        key="curl_input_area",
        placeholder="curl 'https://app.easypos.vn/...' -H 'Authorization: Bearer ...' ..."
    )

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
                    "method": parsed["method"],
                    "url": base_url,
                    "query_params": query_params,
                    "headers": parsed["headers"].copy(),
                    "body_type": parsed.get("body_type", "none")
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

    # --------------------- Request Editor giống Postman ---------------------
    st.markdown("### Request Editor")

    col_method, col_url, col_spacer, col_send = st.columns([1, 5, 1, 1.2])
    with col_method:
        st.session_state.editor["method"] = st.selectbox(
            "Method",
            ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
            index=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD",
                   "OPTIONS"].index(st.session_state.editor["method"]),
            key=f"method_{st.session_state.editor_version}"
        )

    with col_url:
        st.session_state.editor["url"] = st.text_input(
            "URL",
            value=st.session_state.editor["url"],
            key=f"url_{st.session_state.editor_version}",
            placeholder="https://app.easypos.vn/api/users"
        )

    with col_send:
        if st.button("Send ➤", type="primary", key="run_curl_btn"):
            try:
                full_url = st.session_state.editor["url"].strip()
                if st.session_state.editor["query_params"]:
                    full_url += ("?" if "?" not in full_url else "&") + \
                        urlencode(
                            st.session_state.editor["query_params"], doseq=True)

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
                                files[key] = (
                                    uploaded_file.name,
                                    uploaded_file.getvalue(),
                                    uploaded_file.type or 'application/octet-stream'
                                )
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

                # DETECT SWAGGER SAU KHI SEND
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

            except Exception as e:
                st.error(f"Lỗi khi gửi request: {e}")
                import traceback
                st.code(traceback.format_exc())

    # Tabs giống Postman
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
            params_df,
            num_rows="dynamic",
            key=f"params_editor_{st.session_state.editor_version}"
        )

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
            headers_df,
            num_rows="dynamic",
            key=f"headers_editor_{st.session_state.editor_version}"
        )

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

        body_type = st.radio(
            "Body",
            options=body_options,
            index=body_options.index(current_body_type),
            horizontal=True,
            key=f"body_type_radio_{st.session_state.editor_version}"
        )
        st.session_state.editor["body_type"] = body_type

        if body_type == "none":
            st.info("No body")

        elif body_type == "form-data":
            st.markdown("**multipart/form-data**")
            form_data_dict = st.session_state.editor["body_formdata"]

            if form_data_dict:
                rows = []
                for key, item in form_data_dict.items():
                    rows.append({
                        "Key": key,
                        "Value": item.get("value", ""),
                        "Type": item.get("type", "Text"),
                        "Description": item.get("desc", "")
                    })
                form_df = pd.DataFrame(rows)
            else:
                form_df = pd.DataFrame(
                    columns=["Key", "Value", "Type", "Description"])

            edited_form = st.data_editor(
                form_df,
                num_rows="dynamic",
                key=f"form_editor_{st.session_state.editor_version}",
                column_config={
                    "Key": st.column_config.TextColumn("Key", required=True),
                    "Value": st.column_config.TextColumn("Value"),
                    "Type": st.column_config.SelectboxColumn("Type", options=["Text", "File"], required=True),
                    "Description": st.column_config.TextColumn("Description")
                }
            )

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
                        uploaded_file = st.file_uploader(
                            f"Chọn file cho {key}",
                            key=f"uploader_{st.session_state.editor_version}_{idx}_{key}",
                            label_visibility="collapsed"
                        )

                        if uploaded_file is not None:
                            file_key = f"uploaded_file_{idx}_{key}"
                            st.session_state[file_key] = uploaded_file
                            new_form[key] = {
                                "value": uploaded_file.name,
                                "type": "File",
                                "desc": desc,
                                "uploaded_file": uploaded_file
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
                urlenc_df,
                num_rows="dynamic",
                key=f"urlenc_editor_{st.session_state.editor_version}"
            )

            new_urlenc = {}
            for _, row in edited_urlenc.iterrows():
                key = str(row["Key"]).strip() if pd.notna(row["Key"]) else ""
                if key:
                    value = str(row["Value"]) if pd.notna(row["Value"]) else ""
                    new_urlenc[key] = value
            st.session_state.editor["body_urlencoded"] = new_urlenc

        elif body_type == "raw":
            st.markdown("**Raw body**")
            lang = "json"
            content_type = st.session_state.editor["headers"].get(
                "Content-Type", "").lower()
            if "xml" in content_type:
                lang = "xml"
            elif "text" in content_type or "javascript" in content_type:
                lang = "text"

            st.session_state.editor["body_raw"] = st.text_area(
                "Raw body",
                value=st.session_state.editor["body_raw"],
                height=300,
                key=f"raw_body_{st.session_state.editor_version}"
            )

    # --------------------- Response ---------------------
    st.markdown("---")
    if "curl_response" in st.session_state and st.session_state.curl_response is not None:
        response = st.session_state.curl_response
        st.markdown("### 📩 Response")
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

    # Lấy Swagger và tính độ phức tạp schema TRƯỚC để hiển thị đề xuất
    detected_swagger = st.session_state.get("swagger_data")
    detected_file = st.session_state.get("swagger_file")

    if not detected_swagger and st.session_state.editor.get("url"):
        full_url = st.session_state.editor["url"].strip()
        method = st.session_state.editor["method"].lower()
        detected_swagger, detected_file = st.session_state.detect_swagger_for_endpoint(
            full_url, method)

    # Tính độ phức tạp schema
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

    # Tính số lượng đề xuất THÔNG MINH (dành cho API thực tế như của bạn)
    num_fields = len(resolved_schema.get("properties", {})
                     ) if resolved_schema else 6
    num_required = len(resolved_schema.get(
        "required", [])) if resolved_schema else 0

    # Các field thường có business logic quan trọng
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
    suggested_total = max(20, min(50, suggested_total))

    # HIỂN THỊ ĐỀ XUẤT SỐ LƯỢNG NGAY LẬP TỨC
    if detected_swagger:
        # DEBUG
        # st.success(f"🟢 Đã detect Swagger: **{detected_file}**")
        st.info(f"🔍 Schema có **{num_fields} fields** (trong đó **{num_important} field quan trọng** như code, name, amount...) → "
                f"**Đề xuất sinh {suggested_total} testcase** để bao quát đầy đủ validation thực tế")
    else:
        st.info(
            "🔵 Không có Swagger → Đề xuất sinh **25 testcase** dựa trên request/response thực tế")
        suggested_total = 25

    col_gen, col_info = st.columns([2, 3])

    with col_gen:
        # LỰA CHỌN CÁCH SINH TRƯỚC KHI ẤN NÚT
        gen_option = st.radio(
            "Chọn cách sinh testcase",
            [
                f"Batch 1: Positive + Validation cơ bản (~{min(25, suggested_total)} case) – Nhanh nhất",
                f"Toàn bộ (~{suggested_total} case, tự động chia {max(1, (suggested_total-1)//25 + 1)} batch) – Bao quát nhất",
                "Tùy chỉnh số lượng"
            ],
            index=1,  # Mặc định chọn "Toàn bộ"
            key="gen_option_radio"
        )

        if "Tùy chỉnh" in gen_option:
            target_total = st.number_input(
                "Số testcase muốn sinh",
                min_value=10,
                max_value=50,
                value=suggested_total,
                step=5,
                key="custom_num_cases"
            )
        else:
            target_total = suggested_total

        # NÚT GEN TESTCASE
        if st.button("Gen Testcase", type="primary", key="gen_btn_curl", use_container_width=True):
            if "curl_response" not in st.session_state:
                st.warning(
                    "Vui lòng bấm **Send** trước để có response thực tế!")
                st.stop()

            # Xác định các batch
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

            # Lấy model và API key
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

            # Chuẩn bị request/response info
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

            # Sinh từng batch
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
                        request_info=request_info,
                        response_info=response_info,
                        api_key=api_key,
                        model=model,
                        extra_prompt=enhanced_prompt
                    )

                    if batch_testcases and isinstance(batch_testcases, list):
                        all_testcases.extend(batch_testcases)
                        st.success(
                            f"✅ Batch {batch_idx + 1}: Sinh được {len(batch_testcases)} testcase")
                    else:
                        st.error(
                            f"Batch {batch_idx + 1} không sinh được testcase nào")

            # Hoàn tất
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

        st.selectbox(
            "Chọn AI model",
            [
                "Grok (xAI)",
                "Gemini 3 Pro Preview (Thinking)",
                "Gemini 3 Flash Preview (Nhanh nhất)",
                "Deep Research Pro Preview (Nghiên cứu sâu)",
                "Gemini 2.5 Pro (Ổn định)",
                "GPT-4o (OpenAI)"
            ],
            key="ai_model_select",
            index=4
        )

    # ====================== HIỂN THỊ DANH SÁCH TESTCASE (CHỐNG LẶP HOÀN HẢO) ======================
    if "generated_testcases" in st.session_state and st.session_state.generated_testcases:
        testcases = st.session_state.generated_testcases
        st.markdown(
            f"### 📋 Danh sách **{len(testcases)} testcase** được sinh tự động")

        for idx, tc in enumerate(testcases, start=1):  # Đánh số liên tục từ 1
            # Lấy name từ AI, nếu rỗng hoặc chỉ khoảng trắng → fallback
            ai_name = (tc.get('name') or "").strip()

            # Nếu AI không sinh name hoặc name quá chung chung → dùng fallback thông minh
            if not ai_name:
                fallback_name = f"{tc.get('type', 'Testcase')} {idx}"
            else:
                # Đảm bảo name có số thứ tự ở đầu để tránh trùng (rất quan trọng!)
                # Ví dụ: TC01_Validation_InvalidVatRate
                fallback_name = f"TC{idx:02d}_{ai_name}"

            tc_name = fallback_name

            tc_desc = tc.get('description', 'No description')
            tc_type = tc.get('type', 'Unknown')

            badge_color = {
                "Positive": "🟢",
                "Negative": "🔴",
                "Validation": "🟡",
                "Edge": "🟠",
                "Security": "⚫"
            }.get(tc_type, "🔵")

            # Tiêu đề expander: luôn có số thứ tự + badge + name
            expander_title = f"{badge_color} {tc_name}"
            if tc_desc:
                expander_title += f" - {tc_desc}"

            with st.expander(expander_title, expanded=False):
                st.write(f"**Type:** {tc_type}")
                st.write("**Expected Status:**",
                         f"<span style='color: {'green' if tc.get('expected_status', 200) == 200 else 'red'}; font-weight: bold;'>{tc.get('expected_status', 200)}</span>",
                         unsafe_allow_html=True)

                modified_req = tc.get("modified_request", {})
                if modified_req:
                    full_body = modified_req.get("body", {})
                    full_headers = st.session_state.editor["headers"].copy()
                    full_headers.update(modified_req.get("headers", {}))

                    if full_body:
                        st.markdown("**Request Body (JSON):**")
                        body_json_str = json.dumps(
                            full_body, indent=2, ensure_ascii=False)
                        st.code(body_json_str, language="json")
                        st.download_button(
                            label="Download Body JSON",
                            data=body_json_str,
                            file_name=f"{tc_name.replace(' ', '_')}_body.json",
                            mime="application/json",
                            key=f"dl_body_{idx}"
                        )

                    # Gen cURL
                    curl_parts = ["curl -X",
                                  st.session_state.editor["method"].upper()]
                    curl_parts.append(f"'{st.session_state.editor['url']}'")
                    for h_key, h_val in full_headers.items():
                        escaped_val = str(h_val).replace("'", "'\\''")
                        curl_parts.append(f"-H '{h_key}: {escaped_val}'")
                    if full_body:
                        escaped_body = json.dumps(
                            full_body, ensure_ascii=False).replace("'", "'\\''")
                        curl_parts.append(f"-d '{escaped_body}'")

                    curl_command = " \\\n  ".join(curl_parts)
                    st.markdown("**cURL Command**")
                    st.code(curl_command, language="bash")
                    st.download_button(
                        label="Download cURL",
                        data=curl_command,
                        file_name=f"{tc_name.replace(' ', '_')}.curl",
                        mime="text/x-shellscript",
                        key=f"dl_curl_{idx}"
                    )

                if tc.get("expected_body") is not None:
                    st.markdown("**Expected Response Body:**")
                    if tc["expected_body"] is None:
                        st.info("Không kiểm tra response body cụ thể")
                    else:
                        st.json(tc["expected_body"], expanded=False)

                if st.button("Gen Test Script", key=f"gen_script_ai_{idx}"):
                    script = generate_postman_test_from_ai_case(
                        tc, st.session_state.curl_response_json)
                    st.code(script, language="javascript")
                    st.download_button(
                        "⬇ Tải Script",
                        script,
                        file_name=f"{tc_name.replace(' ', '_')}.js",
                        mime="text/javascript",
                        key=f"dl_ai_script_{idx}"
                    )

        # ==================== EXPORT POSTMAN COLLECTION ====================
        if "generated_testcases" in st.session_state and st.session_state.generated_testcases:
            # ← Dòng quan trọng: gán lại biến cục bộ
            testcases = st.session_state.generated_testcases
            num_cases = len(testcases)

            current_url = st.session_state.editor.get("url", "")
            endpoint_name = "endpoint"
            if current_url:
                parsed_url = urlparse(current_url)
                endpoint_name = parsed_url.path.strip(
                    "/").split("/")[-1] or "endpoint"

            collection_file_name = f"Generated_{st.session_state.editor.get('method', 'GET').upper()}_{endpoint_name}_{num_cases}_cases.json"

            if st.button(f"🚀 Export Postman Collection ({num_cases} Testcases)", type="primary", use_container_width=True):
                with st.spinner(f"Đang tạo Postman Collection với {num_cases} request..."):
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

                    st.download_button(
                        label=f"⬇️ Tải Postman Collection ({num_cases} requests).json",
                        data=collection_json,
                        file_name=collection_file_name,
                        mime="application/json",
                        use_container_width=True
                    )

                    st.success(
                        f"✅ Đã tạo xong Collection với {num_cases} request! Import vào Postman và chạy ngay.")
                    st.balloons()
        else:
            st.info(
                "Chưa có testcase nào được sinh. Vui lòng bấm 'Gen Testcase' trước.")
            st.success(
                f"✅ Đã tạo xong Collection với {num_cases} request! Import vào Postman và chạy ngay.")
            st.balloons()
    else:
        st.info("Chưa có testcase nào được sinh. Vui lòng bấm 'Gen Testcase' trước.")

    # ====================== RUN POSTMAN COLLECTION TRỰC TIẾP ======================
    st.markdown("## 🧪 Run Postman Collection")

    if st.button("▶ Run Collection & Show Failures", type="primary", use_container_width=True, key="run_collection_btn"):
        if "last_collection_json" not in st.session_state or not st.session_state.last_collection_json:
            st.error("❌ Chưa có collection để chạy!")
            st.info(
                "Vui lòng bấm nút **Export Postman Collection** (nút đỏ phía trên) trước, sau đó bấm Run lại.")
            st.stop()

        with st.spinner("Đang chạy Newman... (có thể mất 30-90 giây tùy số lượng testcase)"):
            try:
                with tempfile.TemporaryDirectory() as tmp_dir:
                    collection_path = os.path.join(tmp_dir, "collection.json")
                    report_path = os.path.join(tmp_dir, "report.json")

                    with open(collection_path, "w", encoding="utf-8") as f:
                        f.write(st.session_state.last_collection_json)

                    cmd = [
                        "npx", "newman", "run", collection_path,
                        "--reporters", "cli,json",
                        "--reporter-json-export", report_path,
                        "--suppress-exit-code",
                        "--timeout-request", "30000"
                    ]

                    result = sp.run(" ".join(cmd), shell=True,
                                    capture_output=True, text=True, timeout=600)

                    # Hiển thị log để debug dễ hơn
                    if result.stdout:
                        with st.expander("📋 Log chi tiết từ Newman", expanded=False):
                            st.code(result.stdout)

                    if result.stderr:
                        with st.expander("⚠️ Cảnh báo/Lỗi từ Newman", expanded=True):
                            st.code(result.stderr)

                    if not os.path.exists(report_path):
                        st.error(
                            "❌ Newman chạy xong nhưng không tạo được file report.json")
                        st.info(
                            "Có thể collection rỗng hoặc chưa cài đầy đủ newman reporter.")
                        st.stop()

                    with open(report_path, "r", encoding="utf-8") as f:
                        try:
                            report = json.load(f)
                        except json.JSONDecodeError as e:
                            st.error(
                                f"❌ File report bị lỗi định dạng JSON: {e}")
                            st.stop()

                    if not isinstance(report, dict) or "run" not in report or "executions" not in report["run"]:
                        st.error(
                            "❌ Report không đúng định dạng (có thể collection rỗng)")
                        st.stop()

                    st.session_state.newman_report = report

            except FileNotFoundError:
                st.error("❌ Không tìm thấy lệnh 'npx' hoặc 'newman'")
                st.info(
                    "Bạn cần cài Node.js để dùng tính năng này:\n"
                    "1. Tải và cài Node.js LTS từ https://nodejs.org\n"
                    "2. Mở Command Prompt và chạy:\n"
                    "   `npm install -g newman newman-reporter-json`"
                )
            except sp.TimeoutExpired:
                st.error(
                    "❌ Chạy Newman quá thời gian (10 phút). Có request bị treo.")
            except Exception as e:
                st.error(f"❌ Lỗi không mong muốn khi chạy Newman: {e}")
                import traceback
                st.code(traceback.format_exc())

    # Hiển thị kết quả chạy Collection
        # ==================== HIỂN THỊ KẾT QUẢ NEWMAN - CHIA TAB PASS / FAIL ====================
    if st.session_state.get("newman_report"):
        report = st.session_state.newman_report
        executions = report.get("run", {}).get("executions", [])
        total_requests = len(executions)

        passed_testcases = []
        failed_testcases = {}

        for execution in executions:
            item_name = execution.get("item", {}).get(
                "name", "Unknown Testcase")
            assertions = execution.get("assertions", [])

            # Lấy script từ event (thường là test script)
            test_script = ""
            pre_request_script = ""
            events = execution.get("item", {}).get("event", [])
            for event in events:
                if event.get("listen") == "test":
                    exec_lines = event.get("script", {}).get("exec", [])
                    test_script = "\n".join(exec_lines)
                elif event.get("listen") == "prerequest":
                    exec_lines = event.get("script", {}).get("exec", [])
                    pre_request_script = "\n".join(exec_lines)

            # Kiểm tra assertion fail
            tc_failures = []
            for assertion in assertions:
                if assertion.get("error"):
                    tc_failures.append({
                        "assertion": assertion.get("assertion", "Unknown"),
                        "error": assertion["error"].get("message", "No message")
                    })

            tc_info = {
                "name": item_name,
                "pre_request_script": pre_request_script,
                "test_script": test_script
            }

            if tc_failures:
                failed_testcases[item_name] = {
                    "info": tc_info,
                    "failures": tc_failures,
                    "failed_count": len(tc_failures)
                }
            else:
                passed_testcases.append(tc_info)

        total_passed = len(passed_testcases)
        total_failed = len(failed_testcases)

        # Tổng quan
        st.markdown("### 📊 Kết quả chạy Collection")
        col1, col2, col3 = st.columns(3)
        with col1:
            st.metric("Tổng Testcase", total_requests)
        with col2:
            st.metric("✅ PASSED", total_passed)
        with col3:
            st.metric("❌ FAILED", total_failed)

        if total_requests == 0:
            st.warning("Không có testcase nào được chạy.")
            st.stop()

        # Chia tab Pass / Fail
        tab_pass, tab_fail = st.tabs(["✅ PASSED", "❌ FAILED"])

        with tab_pass:
            if total_passed > 0:
                st.success(f"**{total_passed} testcase PASSED** – Tuyệt vời!")
                for idx, tc in enumerate(passed_testcases, 1):
                    with st.expander(f"✅ {idx}. {tc['name']}", expanded=False):
                        st.write("**Status:** PASSED 🎉")

                        if tc["pre_request_script"].strip():
                            st.markdown("**Pre-request Script**")
                            st.code(tc["pre_request_script"],
                                    language="javascript")

                        if tc["test_script"].strip():
                            st.markdown("**Test Script**")
                            st.code(tc["test_script"], language="javascript")
                        else:
                            st.info(
                                "Không có test script (chỉ check status code)")
            else:
                st.info("Không có testcase nào PASSED.")

        with tab_fail:
            if total_failed > 0:
                st.error(f"**{total_failed} testcase FAILED**")
                for idx, (tc_name, data) in enumerate(failed_testcases.items(), 1):
                    tc = data["info"]
                    failures = data["failures"]
                    with st.expander(f"❌ {idx}. {tc_name} — {data['failed_count']} assertion FAILED", expanded=True):
                        st.write(f"**Testcase:** {tc_name}")
                        st.write(
                            f"**Số assertion fail:** {data['failed_count']}")

                        st.markdown("---")
                        st.markdown("**Chi tiết lỗi:**")
                        for i, f in enumerate(failures, 1):
                            st.write(f"**{i}.** {f['assertion']}")
                            st.code(f["error"], language=None)

                        st.markdown("---")
                        if tc["pre_request_script"].strip():
                            st.markdown("**Pre-request Script**")
                            st.code(tc["pre_request_script"],
                                    language="javascript")

                        if tc["test_script"].strip():
                            st.markdown("**Test Script**")
                            st.code(tc["test_script"], language="javascript")
                        else:
                            st.info("Không có test script chi tiết")
            else:
                st.success("Không có testcase nào FAILED – Hoàn hảo!")

        if total_passed == total_requests:
            st.balloons()

    # ====================== CẤU HÌNH THỦ CÔNG & GENERATE SCRIPT ======================
    st.subheader("🔧 Cấu hình thủ công & Generate Postman Script")

    body_raw_dummy = st.session_state.editor.get("body_raw", "")
    row_dummy = {"body": body_raw_dummy}

    render_dynamic_config(row_dummy, body_raw_dummy,
                          "json", "cURL", pd.DataFrame())
    render_assertion_ui(row_dummy, st.session_state.get(
        "curl_response_json"), 200, prefix="curl")

    pre_script = generate_pre_request_script(
        row_dummy,
        st.session_state.dynamic_configs,
        st.session_state.header_configs
    )

    if "let body =" in pre_script or "pm.request.headers.upsert" in pre_script:
        st.markdown("### Pre-request Script")
        st.code(pre_script, language="javascript")
        st.download_button(
            "⬇️ Tải Pre-request Script",
            pre_script,
            file_name="pre_request_curl.js",
            mime="text/javascript"
        )
    else:
        st.info("Chưa có giá trị động nào được cấu hình → Pre-request Script trống")

    assertions_current = st.session_state.get("assertions_curl", {})
    if assertions_current:
        test_script = generate_postman_test(
            assertions_current,
            st.session_state.get("selected_status_curl", 200)
        )
        st.markdown("### Test Script")
        st.code(test_script, language="javascript")
        st.download_button(
            "⬇️ Tải Test Script",
            test_script,
            file_name="test_curl.js",
            mime="text/javascript"
        )
    else:
        st.info("Chưa có assertion nào → Test Script trống")
