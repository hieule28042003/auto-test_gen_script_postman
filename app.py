# app.py
import streamlit as st
import pandas as pd
import requests
import json
from urllib.parse import urlparse, parse_qs

from components.utils import parse_body, parse_curl_command, flatten_json, parse_headers
from components.generators import generate_pre_request_script, generate_postman_test
from components.ui import render_dynamic_config, render_header_config, render_assertion_ui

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

# State cho editor cURL
if "editor" not in st.session_state:
    st.session_state.editor = {
        "method": "GET",
        "url": "",
        "headers": {},
        "body_raw": ""
    }

tab1, tab2 = st.tabs(["📊 Từ Excel", "🔗 Paste cURL"])
with tab1:
    uploaded_file = st.file_uploader(
        "📥 Upload file Excel testcase", type=["xlsx"])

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

        st.subheader("📄 Danh sách testcase")
        st.dataframe(df)

        if "current_tc" not in st.session_state:
            st.session_state.current_tc = None
        if "response_json" not in st.session_state:
            st.session_state.response_json = None

        selected_tc = st.selectbox("🎯 Chọn testcase", df["tc_id"].tolist())

        if st.session_state.current_tc != selected_tc:
            st.session_state.current_tc = selected_tc
            st.session_state.response_json = None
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

        st.subheader("🚀 Thực thi API")

        if st.button("▶️ Chạy API"):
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
                elif mode == "form-data":
                    data, files = body
                    kwargs["data"] = data
                    kwargs["files"] = files

                response = requests.request(**kwargs)
                st.session_state.response_status_code = response.status_code

                try:
                    resp_json = response.json()
                    st.session_state.response_json = resp_json
                except:
                    st.session_state.response_json = {"error": response.text}

                if response.status_code != expected_status_from_excel:
                    st.warning(
                        f"⚠️ Mã trạng thái không khớp: nhận {response.status_code}, mong đợi {expected_status_from_excel}")

            except Exception as e:
                st.error(str(e))

        if st.session_state.response_json is not None:
            st.write("**Kết quả API:**")
            st.write("**Mã trạng thái HTTP:**",
                     st.session_state.response_status_code)
            st.json(st.session_state.response_json)

            if st.button("🗑️ Xóa kết quả hiện tại"):
                st.session_state.response_json = None
                st.session_state.response_status_code = None
                st.rerun()

        if st.session_state.response_json is not None:
            render_dynamic_config(row, body_raw, body_type, selected_tc, df)
            render_header_config(headers_raw, body_type, selected_tc, df)
            render_assertion_ui(row, st.session_state.response_json,
                                expected_status_from_excel, prefix="excel")

            assertions_current = st.session_state.get("assertions_excel", {})
            if assertions_current:
                st.subheader("📜 Postman Scripts")

                pre_script = generate_pre_request_script(
                    row,
                    st.session_state.dynamic_configs,
                    st.session_state.header_configs,
                    save_to_collection=st.session_state.save_to_collection,
                    collection_var_name=st.session_state.collection_var_name
                )
                st.markdown("### Pre-request Script (thay đổi body & header)")
                st.code(pre_script, language="javascript")
                st.download_button(
                    "⬇️ Tải Pre-request Script",
                    pre_script,
                    file_name=f"{selected_tc}_pre-request.js",
                    key="download_pre_excel"
                )

                test_script = generate_postman_test(
                    assertions_current,
                    st.session_state.get("selected_status_excel", 200)
                )
                st.markdown("### Test Script (kiểm tra response)")
                st.code(test_script, language="javascript")
                st.download_button(
                    "⬇️ Tải Test Script",
                    test_script,
                    file_name=f"{selected_tc}_test.js",
                    key="download_test_excel"
                )

with tab2:
    st.subheader("🔗 Paste cURL → Request Editor")
    st.info("Paste cURL → Parse & Fill → chỉnh sửa → Run → generate script")

    # Version để thay đổi key widget - giúp reset hoàn toàn
    if "editor_version" not in st.session_state:
        st.session_state.editor_version = 0

       # Nút Clear Editor - reset cả editor và assertion
    col_clear, col_spacer = st.columns([3, 7])
    with col_clear:
        if st.button("🗑️ Clear Editor (xóa sạch dữ liệu cũ)", type="secondary", key="clear_editor_btn"):
            # Reset editor
            st.session_state.editor = {
                "method": "GET",
                "url": "",
                "headers": {},
                "body_raw": ""
            }
            # Reset assertion curl
            if "assertions_curl" in st.session_state:
                del st.session_state.assertions_curl
            # Reset selected status curl
            if "selected_status_curl" in st.session_state:
                del st.session_state.selected_status_curl
            # Reset response nếu có
            if "curl_response" in st.session_state:
                del st.session_state.curl_response
            if "curl_response_json" in st.session_state:
                del st.session_state.curl_response_json
            if "response_status_code" in st.session_state:
                del st.session_state.response_status_code

            # Tăng version để widget reset hoàn toàn
            st.session_state.editor_version += 1

            st.success("Editor và phần kiểm tra response đã được xóa sạch!")
            st.rerun()

    # State editor
    if "editor" not in st.session_state:
        st.session_state.editor = {
            "method": "GET",
            "url": "",
            "headers": {},
            "body_raw": ""
        }

    curl_input = st.text_area(
        "Paste cURL command vào đây",
        height=150,
        key="curl_input_area"
    )

    col_parse, col_spacer2 = st.columns([3, 7])
    with col_parse:
        if st.button("Parse cURL & Fill Editor", type="primary", key="parse_btn"):
            if curl_input.strip():
                try:
                    parsed = parse_curl_command(curl_input)

                    body_str = ""
                    if parsed.get("json"):
                        body_str = json.dumps(
                            parsed["json"], indent=2, ensure_ascii=False)
                    elif parsed.get("data"):
                        body_str = parsed["data"]

                    # Cập nhật editor + tăng version để reset widget
                    st.session_state.editor = {
                        "method": parsed["method"],
                        "url": parsed["url"],
                        "headers": parsed["headers"].copy(),
                        "body_raw": body_str
                    }
                    st.session_state.editor_version += 1  # Buộc widget render lại từ đầu

                    st.success("Đã parse và cập nhật editor với cURL mới!")
                    st.rerun()

                except Exception as e:
                    st.error(f"Lỗi parse cURL: {e}")
            else:
                st.warning("Vui lòng paste cURL")

    # Request Editor - key động dựa trên version
    version = st.session_state.editor_version

    st.markdown("### Request Editor")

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
    # Headers - XÓA NGAY 1 CLICK, CHÍNH XÁC, KHÔNG DOUBLE CLICK
    st.markdown("**Headers**")
    headers = st.session_state.editor["headers"].copy()

    # Duyệt theo key, dùng st.form để tránh rerun giữa chừng
    with st.form(key="headers_form"):
        keys_to_delete = []
        updated_headers = headers.copy()

        for key in headers:
            col1, col2, col3 = st.columns([3, 4, 1])
            with col1:
                new_key = st.text_input(
                    "Key", value=key, key=f"header_key_{key}_{st.session_state.editor_version}", label_visibility="collapsed")
            with col2:
                new_value = st.text_input(
                    "Value", value=headers[key], key=f"header_value_{key}_{st.session_state.editor_version}", label_visibility="collapsed")
            with col3:
                delete_btn = st.form_submit_button(
                    "Xóa", key=f"delete_header_{key}_{st.session_state.editor_version}")

            if delete_btn:
                keys_to_delete.append(key)

            # Cập nhật nếu key/value thay đổi
            if new_key != key:
                updated_headers[new_key] = new_value
                if key in updated_headers:
                    del updated_headers[key]
            else:
                updated_headers[key] = new_value

        # Nút submit form (ẩn đi, chỉ để trigger)
        submitted = st.form_submit_button("Cập nhật Headers", type="primary")

        if submitted or keys_to_delete:
            # Xóa trước
            for k in keys_to_delete:
                updated_headers.pop(k, None)
            # Cập nhật state
            st.session_state.editor["headers"] = updated_headers
            st.rerun()

    # Nút thêm header bên ngoài form
    if st.button("Thêm Header"):
        new_key = f"Header-{len(st.session_state.editor['headers']) + 1}"
        st.session_state.editor["headers"][new_key] = ""
        st.rerun()
    # Body - key động
    st.markdown("**Body (JSON)**")
    body_raw = st.text_area(
        "Body JSON",
        value=st.session_state.editor["body_raw"],
        height=400,
        key=f"body_textarea_{version}"
    )
    st.session_state.editor["body_raw"] = body_raw

    # Run Request (giữ nguyên như trước)
    if st.button("▶️ Run Request", type="primary"):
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

    # Response & Script (giữ nguyên)
    if "curl_response" in st.session_state:
        response = st.session_state.curl_response
        st.markdown("### Response")
        st.write("**Status Code:**", response.status_code)
        st.write("**Headers:**")
        st.json(dict(response.headers))

        try:
            st.markdown("**Body (JSON):**")
            st.json(st.session_state.curl_response_json)
        except:
            st.markdown("**Body (Text):**")
            st.code(st.session_state.curl_response_json)

        st.subheader("Cấu hình & Generate Script")
        row_dummy = {"body": body_raw}
        render_dynamic_config(row_dummy, body_raw, "json",
                              "cURL", pd.DataFrame())
        render_header_config(json.dumps(
            st.session_state.editor["headers"]), "json", "cURL", pd.DataFrame())
        render_assertion_ui(
            row_dummy, st.session_state.curl_response_json, 200, prefix="curl")

        assertions_current = st.session_state.get("assertions_curl", {})
        if assertions_current:
            st.subheader("📜 Postman Scripts từ cURL")
            pre_script = generate_pre_request_script(
                row_dummy,
                st.session_state.dynamic_configs,
                st.session_state.header_configs,
                save_to_collection=st.session_state.save_to_collection,
                collection_var_name=st.session_state.collection_var_name
            )
            st.markdown("### Pre-request Script")
            st.code(pre_script, language="javascript")

            test_script = generate_postman_test(
                assertions_current,
                st.session_state.get("selected_status_curl", 200)
            )
            st.markdown("### Test Script")
            st.code(test_script, language="javascript")
