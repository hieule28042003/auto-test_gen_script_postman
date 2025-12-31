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
                         "curl_response_json", "response_status_code", "generated_testcases"]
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
    # Nút Parse & Fill Editor
    if st.button("Parse cURL & Fill Editor", type="primary", key="parse_fill_btn"):
        if curl_input.strip():
            try:
                parsed = parse_curl_command(curl_input)

                body_str = ""
                if parsed.get("json"):
                    body_str = json.dumps(
                        parsed["json"], indent=2, ensure_ascii=False)
                elif parsed.get("data"):
                    body_str = parsed["data"]

                st.session_state.editor = {
                    "method": parsed["method"],
                    "url": parsed["url"],
                    "headers": parsed["headers"].copy(),
                    "body_raw": body_str
                }
                st.session_state.editor_version += 1
                st.success("Đã parse và cập nhật editor thành công!")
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

    # Body
    st.markdown("**Body (JSON)**")
    body_raw = st.text_area(
        "Body JSON",
        value=st.session_state.editor["body_raw"],
        height=400,
        key=f"body_textarea_{version}"
    )
    st.session_state.editor["body_raw"] = body_raw

    # Run Request
    if st.button("Run Request", type="primary"):
        try:
            body = None
            if body_raw.strip():
                try:
                    body = json.loads(body_raw)
                except json.JSONDecodeError as e:
                    st.error(f"Body JSON không hợp lệ: {e}")
                    st.stop()

            response = requests.request(
                method=method,
                url=url,
                headers=st.session_state.editor["headers"],
                json=body,
                timeout=30
            )

            st.session_state.curl_response = response
            try:
                st.session_state.curl_response_json = response.json()
            except:
                st.session_state.curl_response_json = response.text

            st.session_state.response_status_code = response.status_code
            st.success(f"Run thành công! Status: {response.status_code}")

        except Exception as e:
            st.error(f"Lỗi run request: {e}")

    # Response & Gen Testcase bằng AI
    if "curl_response" in st.session_state:
        response = st.session_state.curl_response
        st.markdown("### Response")
        st.write("**Status Code:**", response.status_code)
        # st.write("**Headers:**")
        # st.json(dict(response.headers))

        try:
            st.markdown("**Body (JSON):**")
            st.json(st.session_state.curl_response_json)
        except:
            st.markdown("**Body (Text):**")
            st.code(st.session_state.curl_response_json)
            # Gen Testcase bằng AI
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
                    st.error(
                        f"Không tìm thấy API key cho {selected_model_name}")
                    st.stop()

                with st.spinner(f"{selected_model_name} đang sinh testcase..."):
                    body_parsed = None
                    if body_raw.strip():
                        try:
                            body_parsed = json.loads(body_raw)
                        except:
                            body_parsed = body_raw

                    request_info = {
                        "method": method,
                        "url": url,
                        "headers": st.session_state.editor["headers"],
                        "body_raw": body_raw,
                        "body_parsed": body_parsed
                    }
                    response_info = {
                        "status_code": response.status_code,
                        "response_json": st.session_state.curl_response_json
                    }

                    testcases = generate_advanced_testcases_with_ai(
                        request_info, response_info, api_key, model)

                    if testcases:
                        st.session_state.generated_testcases = testcases
                        st.success(
                            f"✅ {selected_model_name} đã sinh **{len(testcases)} testcase** đa dạng!")
                        st.balloons()

                    #     # === THÊM LOG CHI TIẾT TỪNG TESTCASE ===
                    #     st.markdown(
                    #         "### 📋 Chi tiết các testcase vừa được sinh:")
                    #     for idx, tc in enumerate(testcases, 1):
                    #         name = tc.get("name", f"Testcase {idx}")
                    #         desc = tc.get("description", "Không có mô tả")
                    #         tc_type = tc.get("type", "Unknown")
                    #         status = tc.get("expected_status", "N/A")

                    #         color = {
                    #             "Positive": "🟢",
                    #             "Negative": "🔴",
                    #             "Validation": "🟠",
                    #             "Edge": "🟡",
                    #             "Security": "⚫"
                    #         }.get(tc_type, "🔵")

                    #         st.markdown(
                    #             f"**{idx}. {color} {name}**  \n*{tc_type} | Status mong đợi: {status}*  \n→ {desc}")
                    #         st.markdown("---")
                    # else:
                    #     st.error(
                    #         "Không sinh được testcase. Kiểm tra console để debug.")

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
                index=4  # Mặc định Gemini 3 Pro Preview
            )

        # Hiển thị testcase AI
        if "generated_testcases" in st.session_state:
            testcases = st.session_state.generated_testcases
            st.markdown(f"### 📋 Danh sách **{len(testcases)} testcase** từ AI")

            for i, tc in enumerate(testcases):
                tc_name = tc.get('name', f'Testcase {i+1}')
                tc_desc = tc.get('description', 'No description')

                with st.expander(f"{tc_name} - {tc_desc}", expanded=False):
                    st.write("**Expected Status:**",
                             f"<span style='color: {'green' if tc.get('expected_status', 200) == 200 else 'red'}; font-weight: bold;'>{tc.get('expected_status', 'Unknown')}</span>",
                             unsafe_allow_html=True)

                    # === HIỂN THỊ MODIFIED REQUEST ===
                    modified_req = tc.get("modified_request", {})
                    if modified_req:
                        full_body = modified_req.get("body", {})
                        # Merge headers: gốc + AI + buộc Content-Type nếu có body
                        full_headers = st.session_state.editor["headers"].copy(
                        )
                        full_headers.update(modified_req.get("headers", {}))
                        if full_body:
                            full_headers["Content-Type"] = "application/json"

                        # Body JSON đẹp
                        st.markdown("**Request Body (JSON):**")
                        body_json_str = json.dumps(
                            full_body, indent=2, ensure_ascii=False)
                        st.code(body_json_str, language="json")

                        # Nút download body
                        st.download_button(
                            label="Download Body JSON",
                            data=body_json_str,
                            file_name=f"{tc_name.replace(' ', '_')}_body.json",
                            mime="application/json",
                            key=f"dl_body_{i}"
                        )

                        # === GEN CURL HOÀN CHỈNH ===
                        curl_parts = ["curl -X", method.upper()]
                        curl_parts.append(f"'{url}'")

                        # Thêm tất cả headers
                        for h_key, h_val in full_headers.items():
                            # Escape dấu nháy trong value
                            escaped_val = str(h_val).replace("'", "'\\''")
                            curl_parts.append(f"-H '{h_key}: {escaped_val}'")

                        # Thêm body nếu có
                        if full_body:
                            escaped_body = json.dumps(
                                full_body, ensure_ascii=False).replace("'", "'\\''")
                            curl_parts.append(f"-d '{escaped_body}'")

                        curl_command = " \\\n  ".join(curl_parts)

                        st.markdown(
                            "**cURL Command**")
                        st.code(curl_command, language="bash")

                        st.download_button(
                            label="Download cURL",
                            data=curl_command,
                            file_name=f"{tc_name.replace(' ', '_')}.curl",
                            mime="text/x-shellscript",
                            key=f"dl_curl_{i}"
                        )

                    # Expected Body
                    if tc.get("expected_body") is not None:
                        st.markdown("**Expected Response Body:**")
                        if tc["expected_body"] is None:
                            st.info("Không kiểm tra response body cụ thể")
                        else:
                            st.json(tc["expected_body"], expanded=False)

                    # Nút Gen Test Script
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

                # === NÚT EXPORT POSTMAN COLLECTION ===
        if "generated_testcases" in st.session_state and st.session_state.generated_testcases:
            testcases = st.session_state.generated_testcases
            num_cases = len(testcases)

            if st.button(f"🚀 Export Postman Collection ({num_cases} AI Testcases)", type="primary", use_container_width=True):
                with st.spinner(f"Đang tạo Postman Collection với {num_cases} request..."):
                    collection = generate_postman_collection(
                        testcases=testcases,
                        base_method=method,
                        base_url=url,
                        base_headers=st.session_state.editor["headers"],
                        # để gen test script chính xác hơn
                        response_sample=st.session_state.curl_response_json,
                        request_body_sample=st.session_state.editor.get(
                            "body_raw", {}),
                        api_key=st.session_state.get("ai_api_key"),
                        model=st.session_state.get("ai_model"))

                    collection_json = json.dumps(
                        collection, indent=2, ensure_ascii=False)

                    st.download_button(
                        label=f"⬇️ Tải Postman Collection ({num_cases} requests).json",
                        data=collection_json,
                        file_name=f"AI_Generated_{method.upper()}_{url.split('/')[-1]}_{num_cases}_cases.json",
                        mime="application/json",
                        use_container_width=True
                    )

                    st.success(
                        f"✅ Đã tạo xong Collection với {num_cases} request! Import vào Postman và chạy ngay.")
                    st.balloons()

        # Cấu hình thủ công & Script cũ
        st.subheader("Cấu hình thủ công & Generate Script")
        row_dummy = {"body": body_raw}
        render_dynamic_config(row_dummy, body_raw, "json",
                              "cURL", pd.DataFrame())
        # render_header_config(json.dumps(
        #     st.session_state.editor["headers"]), "json", "cURL", pd.DataFrame())
        render_assertion_ui(
            row_dummy, st.session_state.curl_response_json, 200, prefix="curl")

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
