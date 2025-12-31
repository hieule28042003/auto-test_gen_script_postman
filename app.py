import streamlit as st
import pandas as pd
import requests
import json

from components.utils import parse_curl_command, flatten_json, parse_headers, parse_body
from components.generators import (
    generate_postman_collection,
    generate_pre_request_script,
    generate_postman_test,
    generate_advanced_testcases_with_ai,
    generate_postman_test_from_ai_case
)
from components.ui import render_dynamic_config, render_assertion_ui, render_header_config

st.set_page_config(
    page_title="API Testcase → Postman Script Generator", layout="wide")
st.title("API Testcase → Postman Script Generator")

# State chung
if "dynamic_configs" not in st.session_state:
    st.session_state.dynamic_configs = {}
if "header_configs" not in st.session_state:
    st.session_state.header_configs = {}
if "save_to_collection" not in st.session_state:
    st.session_state.save_to_collection = False
if "collection_var_name" not in st.session_state:
    st.session_state.collection_var_name = None
if "response_status_code" not in st.session_state:
    st.session_state.response_status_code = None

# State editor version cho Paste cURL
if "editor_version" not in st.session_state:
    st.session_state.editor_version = 0

# State editor cho Paste cURL
if "editor" not in st.session_state:
    st.session_state.editor = {
        "method": "GET",
        "url": "",
        "headers": {},
        "body_raw": ""
    }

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

        if "current_tc" not in st.session_state:
            st.session_state.current_tc = None
        if "response_json_excel" not in st.session_state:
            st.session_state.response_json_excel = None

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
                    assertions_current,
                    st.session_state.get("selected_status_excel", 200)
                )
                st.markdown("### Test Script")
                st.code(test_script, language="javascript")

# ==================== TAB 2: PASTE cURL + GEN AI ====================
with tab2:
    st.subheader("Paste cURL")
    st.info("Paste cURL → Parse & Fill → chỉnh sửa → Run → Gen Testcase bằng AI → Script Postman")

    # Nút Clear Editor
    if st.button("🗑️ Clear Editor (xóa sạch dữ liệu cũ)", type="secondary", key="clear_editor_btn"):
        st.session_state.editor = {
            "method": "GET",
            "url": "",
            "headers": {},
            "body_raw": ""
        }
        keys_to_reset = ["assertions_curl", "selected_status_curl", "curl_response",
                         "curl_response_json", "response_status_code", "generated_testcases",
                         "formdata_types", "formdata_desc"]
        for key in keys_to_reset:
            if key in st.session_state:
                del st.session_state[key]
        st.session_state.editor_version += 1
        st.success("Đã xóa sạch editor, assertion, response và testcase AI!")
        st.rerun()

    curl_input = st.text_area(
        "Paste cURL command vào đây",
        height=150,
        key="curl_input_area"
    )

    if st.button("Parse cURL & Fill Editor", type="primary", key="parse_fill_btn"):
        if curl_input.strip():
            try:
                parsed = parse_curl_command(curl_input)

                st.session_state.editor = {
                    "method": parsed["method"],
                    "url": parsed["url"],
                    "headers": parsed["headers"].copy(),
                }

                if parsed.get("formdata"):
                    st.session_state.editor["formdata"] = parsed["formdata"]
                elif parsed.get("urlencoded"):
                    st.session_state.editor["urlencoded"] = parsed["urlencoded"]
                elif parsed.get("json"):
                    st.session_state.editor["json"] = parsed["json"]
                elif parsed.get("data"):
                    st.session_state.editor["data"] = parsed["data"]
                    st.session_state.editor["body_raw"] = parsed["data"]
                else:
                    st.session_state.editor["body_raw"] = ""

                st.session_state.editor_version += 1
                st.success(
                    "Đã parse và cập nhật editor thành công! 🟢 Form-data được phát hiện và hiển thị bên dưới.")
                st.rerun()
            except Exception as e:
                st.error(f"Lỗi parse cURL: {e}")
        else:
            st.warning("Vui lòng paste cURL")

    # Request Editor
    st.markdown("### Request Editor")
    version = st.session_state.editor_version

    col_method, col_url = st.columns([1, 6])
    with col_method:
        method = st.selectbox(
            "Method",
            ["GET", "POST", "PUT", "PATCH", "DELETE"],
            index=["GET", "POST", "PUT", "PATCH", "DELETE"].index(
                st.session_state.editor["method"]),
            key=f"method_select_{version}"
        )
        st.session_state.editor["method"] = method

    with col_url:
        url = st.text_input(
            "URL",
            value=st.session_state.editor["url"],
            key=f"url_input_{version}"
        )
        st.session_state.editor["url"] = url

    # Headers
    st.markdown("**Headers**")
    headers_copy = st.session_state.editor["headers"].copy()
    keys_to_delete = []
    for key in headers_copy:
        col1, col2, col3 = st.columns([3, 4, 1])
        with col1:
            new_key = st.text_input(
                "Key", value=key, key=f"header_key_{version}_{key}")
        with col2:
            new_value = st.text_input(
                "Value", value=headers_copy[key], key=f"header_value_{version}_{key}")
        with col3:
            if st.button("Xóa", key=f"delete_header_{version}_{key}"):
                keys_to_delete.append(key)

        if new_key != key:
            st.session_state.editor["headers"][new_key] = new_value
            keys_to_delete.append(key)
        else:
            st.session_state.editor["headers"][key] = new_value

    for k in keys_to_delete:
        st.session_state.editor["headers"].pop(k, None)

    if st.button("Thêm Header"):
        st.session_state.editor["headers"][f"Header-{len(st.session_state.editor['headers'])+1}"] = ""
        st.rerun()

    st.markdown("### Body")
    version = st.session_state.editor_version

    # Xác định body type
    body_type = "none"
    body_content = {}

    if "editor" in st.session_state:
        editor = st.session_state.editor

        if "formdata" in editor and editor["formdata"] is not None:
            body_type = "formdata"
            body_content = editor["formdata"]
        elif "urlencoded" in editor and editor["urlencoded"] is not None:
            body_type = "urlencoded"
            body_content = editor["urlencoded"]
        elif "json" in editor and editor["json"] is not None:
            body_type = "json"
            body_content = editor["json"]
        elif "data" in editor and editor["data"] is not None:
            body_type = "raw"
            body_content = editor["data"]

    if body_type == "formdata":
        st.success(
            "🟢 Phát hiện body là **multipart/form-data** – hiển thị giống Postman")
        st.write(f"**Tìm thấy {len(body_content)} field**")

        if "formdata_types" not in st.session_state:
            st.session_state.formdata_types = {k: "Text" for k in body_content}
        if "formdata_desc" not in st.session_state:
            st.session_state.formdata_desc = {k: "" for k in body_content}

        form_data = body_content.copy()
        field_types = st.session_state.formdata_types
        field_descriptions = st.session_state.formdata_desc

        header_cols = st.columns([0.5, 3, 1.2, 4, 2])
        with header_cols[0]:
            st.markdown("**☑**")
        with header_cols[1]:
            st.markdown("**Key**")
        with header_cols[2]:
            st.markdown("**Type**")
        with header_cols[3]:
            st.markdown("**Value**")
        with header_cols[4]:
            st.markdown("**Description**")

        keys_to_delete = []

        for key in list(form_data.keys()):
            cols = st.columns([0.5, 3, 1.2, 4, 2])

            with cols[0]:
                enabled = st.checkbox(
                    "‎", value=True, key=f"enable_{version}_{key}")

            with cols[1]:
                new_key = st.text_input(
                    "‎", value=key, key=f"fd_key_{version}_{key}", label_visibility="collapsed")

            with cols[2]:
                field_type = st.selectbox("‎", ["Text", "File"],
                                          index=["Text", "File"].index(
                                              field_types.get(key, "Text")),
                                          key=f"fd_type_{version}_{key}", label_visibility="collapsed")
                field_types[key] = field_type

            with cols[3]:
                val = form_data[key]
                if field_type == "File":
                    uploaded = st.file_uploader(
                        "‎", key=f"fd_file_{version}_{key}", label_visibility="collapsed")
                    if uploaded:
                        new_val = uploaded
                        st.success(f"✓ {uploaded.name}")
                    else:
                        new_val = None
                        if val and hasattr(val, "name"):
                            st.info(f"File hiện tại: {val.name}")
                        else:
                            st.caption("Chưa chọn file")
                else:
                    new_val = st.text_input("‎", value=str(val), key=f"fd_val_{version}_{key}",
                                            label_visibility="collapsed", placeholder="Nhập giá trị...")

            with cols[4]:
                desc = st.text_input("‎", value=field_descriptions.get(key, ""),
                                     key=f"fd_desc_{version}_{key}", placeholder="Mô tả (tùy chọn)",
                                     label_visibility="collapsed")
                field_descriptions[key] = desc

            if not enabled:
                keys_to_delete.append(key)
            elif new_key != key:
                form_data[new_key] = new_val
                field_types[new_key] = field_type
                field_descriptions[new_key] = desc
                keys_to_delete.append(key)
            else:
                form_data[key] = new_val

        for k in keys_to_delete:
            form_data.pop(k, None)
            field_types.pop(k, None)
            field_descriptions.pop(k, None)

        if st.button("➕ Thêm field mới"):
            new_key = f"new_field_{len(form_data)+1}"
            form_data[new_key] = ""
            field_types[new_key] = "Text"
            field_descriptions[new_key] = ""
            st.rerun()

        st.session_state.editor["formdata"] = form_data
        st.session_state.formdata_types = field_types
        st.session_state.formdata_desc = field_descriptions

    elif body_type == "json":
        st.info("Body là JSON")
        json_str = json.dumps(body_content, indent=2, ensure_ascii=False)
        edited = st.text_area("Body JSON", value=json_str,
                              height=400, key=f"json_{version}")
        try:
            st.session_state.editor["json"] = json.loads(edited)
        except:
            st.warning("JSON không hợp lệ")

    elif body_type == "raw":
        st.info("Body raw")
        raw = st.text_area("Body raw", value=body_content,
                           height=300, key=f"raw_{version}")
        st.session_state.editor["data"] = raw

    else:
        st.info("Không có body")

    # Run Request
    st.markdown("---")
    st.subheader("🚀 Run Request")

    if st.button("Run Request", type="primary", use_container_width=True):
        try:
            current_method = st.session_state.editor.get("method", "GET")
            current_url = st.session_state.editor.get("url", "")
            current_headers = st.session_state.editor["headers"].copy()

            if not current_url:
                st.error("URL không được để trống!")
                st.stop()

            kwargs = {
                "method": current_method.upper(),
                "url": current_url,
                "headers": current_headers,
                "timeout": 30
            }
            if body_type == "formdata":
                st.info(
                    "🔹 Đang gửi **multipart/form-data** (luôn luôn, giống hệt Postman/Chrome)")

                files_payload = {}  # Chứa tất cả field (text + file)

                for key, value in st.session_state.editor["formdata"].items():
                    field_type = st.session_state.formdata_types.get(
                        key, "Text")

                    if field_type == "File":
                        if value is not None and hasattr(value, "getvalue"):
                            files_payload[key] = (
                                value.name,
                                value.getvalue(),
                                value.type or "application/octet-stream"
                            )
                        else:
                            # ⚠️ BẮT BUỘC gửi part rỗng giống Postman
                            files_payload[key] = (
                                "",          # filename rỗng
                                b"",         # content rỗng
                                "application/octet-stream"
                            )

                    else:
                        # Field Text → gửi part text (không filename)
                        files_payload[key] = (
                            None, str(value) if value is not None else "")

                # Luôn dùng files → requests tự set Content-Type: multipart/form-data + boundary đúng
                kwargs["files"] = files_payload

                # Xóa Content-Type thủ công (nếu có) để requests tự generate boundary
                kwargs["headers"].pop("Content-Type", None)
            elif body_type == "json":
                st.info("🔹 Đang gửi **application/json**")
                kwargs["json"] = st.session_state.editor["json"]
            elif body_type == "urlencoded":
                st.info("🔹 Đang gửi **x-www-form-urlencoded**")
                kwargs["data"] = st.session_state.editor["urlencoded"]
            elif body_type == "raw":
                st.info("🔹 Đang gửi body raw")
                kwargs["data"] = st.session_state.editor["data"]
            else:
                st.info("🔹 Gửi request không có body")

            with st.spinner("Đang gửi request..."):
                response = requests.request(**kwargs)

            st.session_state.curl_response = response
            st.session_state.response_status_code = response.status_code
            if response.headers.get('content-type', '').startswith('application/json'):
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
                f"✅ Thành công! Status code: **{response.status_code}**")
            st.rerun()

        except Exception as e:
            st.error(f"❌ Lỗi: {e}")

    # Hiển thị Response
    if "curl_response" in st.session_state:
        response = st.session_state.curl_response
        st.markdown("### 📩 Response")
        st.write(f"**Status Code:** `{response.status_code}`")
        st.write("**Headers:**")
        st.json(dict(response.headers), expanded=False)

    st.markdown("### 📩 Response Body")

    if "curl_response_json" in st.session_state:
        try:
            st.json(st.session_state.curl_response_json)
        except:
            st.code(st.session_state.curl_response_json, language=None)
    else:
        st.info("Chưa có response. Hãy bấm **Run Request**.")

    # ====================== GEN TESTCASE BẰNG AI ======================
    st.markdown("### Gen Testcase bằng AI")

    col_gen, col_model = st.columns([2, 3])

    with col_gen:
        if st.button("Gen Testcase bằng AI", type="primary", key="gen_ai_btn_curl"):
            selected_model_name = st.session_state.get(
                "ai_model_select", "Gemini 3 Pro Preview (Thinking)")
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

            st.session_state.ai_api_key = api_key
            st.session_state.ai_model = model

            if not api_key:
                st.error(f"Không tìm thấy API key cho {selected_model_name}")
                st.stop()

            with st.spinner(f"{selected_model_name} đang sinh testcase..."):
                body_raw = st.session_state.editor.get(
                    "json") or st.session_state.editor.get("data") or ""
                body_parsed = None
                if body_raw:
                    if isinstance(body_raw, str):
                        try:
                            body_parsed = json.loads(body_raw)
                        except:
                            body_parsed = body_raw
                    else:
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

                testcases = generate_advanced_testcases_with_ai(
                    request_info, response_info, api_key, model)

                if testcases:
                    st.session_state.generated_testcases = testcases
                    st.success(
                        f"✅ {selected_model_name} đã sinh **{len(testcases)} testcase** đa dạng!")
                    st.balloons()
                else:
                    st.error("Không sinh được testcase nào.")

    with col_model:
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

    # ====================== HIỂN THỊ DANH SÁCH TESTCASE AI ======================
    if "generated_testcases" in st.session_state and st.session_state.generated_testcases:
        testcases = st.session_state.generated_testcases
        st.markdown(f"### 📋 Danh sách **{len(testcases)} testcase** từ AI")

        for i, tc in enumerate(testcases):
            tc_name = tc.get('name', f'Testcase {i+1}')
            tc_desc = tc.get('description', 'No description')

            with st.expander(f"{tc_name} - {tc_desc}", expanded=False):
                st.write("**Expected Status:**",
                         f"<span style='color: {'green' if tc.get('expected_status', 200) == 200 else 'red'}; font-weight: bold;'>{tc.get('expected_status', 'Unknown')}</span>",
                         unsafe_allow_html=True)

                modified_req = tc.get("modified_request", {})
                if modified_req:
                    full_body = modified_req.get("body", {})
                    full_headers = st.session_state.editor["headers"].copy()
                    full_headers.update(modified_req.get("headers", {}))
                    if full_body:
                        full_headers["Content-Type"] = "application/json"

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
                            key=f"dl_body_{i}"
                        )

                    # Gen cURL hoàn chỉnh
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
                        key=f"dl_curl_{i}"
                    )

                if tc.get("expected_body") is not None:
                    st.markdown("**Expected Response Body:**")
                    if tc["expected_body"] is None:
                        st.info("Không kiểm tra response body cụ thể")
                    else:
                        st.json(tc["expected_body"], expanded=False)

                if st.button("Gen Test Script", key=f"gen_script_ai_{i}"):
                    script = generate_postman_test_from_ai_case(
                        tc, st.session_state.curl_response_json)
                    st.code(script, language="javascript")
                    st.download_button(
                        "⬇Tải Script",
                        script,
                        file_name=f"AI_{i+1}_{tc.get('name', 'test').replace(' ', '_')}.js",
                        mime="text/javascript",
                        key=f"dl_ai_script_{i}"
                    )

        # Nút Export Postman Collection
        num_cases = len(testcases)
        if st.button(f"🚀 Export Postman Collection ({num_cases} AI Testcases)", type="primary", use_container_width=True):
            with st.spinner(f"Đang tạo Postman Collection với {num_cases} request..."):
                collection = generate_postman_collection(
                    testcases=testcases,
                    base_method=st.session_state.editor["method"],
                    base_url=st.session_state.editor["url"],
                    base_headers=st.session_state.editor["headers"],
                    response_sample=st.session_state.curl_response_json,
                    request_body_sample=st.session_state.editor.get(
                        "json") or st.session_state.editor.get("data") or {},
                    api_key=st.session_state.get("ai_api_key"),
                    model=st.session_state.get("ai_model")
                )

                collection_json = json.dumps(
                    collection, indent=2, ensure_ascii=False)

                st.download_button(
                    label=f"⬇️ Tải Postman Collection ({num_cases} requests).json",
                    data=collection_json,
                    file_name=f"AI_Generated_{st.session_state.editor['method'].upper()}_{st.session_state.editor['url'].split('/')[-1]}_{num_cases}_cases.json",
                    mime="application/json",
                    use_container_width=True
                )

                st.success(
                    f"✅ Đã tạo xong Collection với {num_cases} request! Import vào Postman và chạy ngay.")
                st.balloons()

    # ====================== CẤU HÌNH THỦ CÔNG & SCRIPT CŨ ======================
    st.subheader("Cấu hình thủ công & Generate Script")
    body_raw_dummy = st.session_state.editor.get(
        "json") or st.session_state.editor.get("data") or ""
    row_dummy = {"body": body_raw_dummy}

    render_dynamic_config(row_dummy, body_raw_dummy,
                          "json", "cURL", pd.DataFrame())
    render_assertion_ui(row_dummy, st.session_state.get(
        "curl_response_json"), 200, prefix="curl")

    assertions_current = st.session_state.get("assertions_curl", {})
    if assertions_current:
        st.subheader("📜 Postman Scripts (từ assertion thủ công)")
        pre_script = generate_pre_request_script(
            row_dummy, st.session_state.dynamic_configs, st.session_state.header_configs)
        st.markdown("### Pre-request Script")
        st.code(pre_script, language="javascript")

        test_script = generate_postman_test(
            assertions_current, st.session_state.get("selected_status_curl", 200))
        st.markdown("### Test Script")
        st.code(test_script, language="javascript")
