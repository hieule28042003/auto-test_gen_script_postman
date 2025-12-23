# app.py
import streamlit as st
import pandas as pd
import requests
import json
import os
from urllib.parse import urlparse, parse_qs

from components.utils import (
    flatten_json,
    extract_fields,
    parse_headers,
    parse_body,
    parse_curl_command
)
from components.generators import (
    generate_pre_request_script,
    generate_postman_test
)
from components.ui import (
    render_dynamic_config,
    render_header_config,
    render_assertion_ui
)

st.set_page_config(
    page_title="API Testcase → Postman Script Generator", layout="wide")
st.title("🧪 API Testcase → Postman Script Generator")

# Tabs luôn hiển thị ngay từ đầu
tab1, tab2 = st.tabs(["📊 Từ Excel", "🔗 Paste cURL"])

with tab1:
    st.subheader("Từ Excel")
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

        # Session State
        if "current_tc" not in st.session_state:
            st.session_state.current_tc = None
        if "response_json" not in st.session_state:
            st.session_state.response_json = None
        if "response_status_code" not in st.session_state:
            st.session_state.response_status_code = None
        if "dynamic_configs" not in st.session_state:
            st.session_state.dynamic_configs = {}
        if "header_configs" not in st.session_state:
            st.session_state.header_configs = {}
        if "assertions" not in st.session_state:
            st.session_state.assertions = {}
        if "selected_status" not in st.session_state:
            st.session_state.selected_status = 200
        if "save_to_collection" not in st.session_state:
            st.session_state.save_to_collection = False
        if "collection_var_name" not in st.session_state:
            st.session_state.collection_var_name = None

        selected_tc = st.selectbox("🎯 Chọn testcase", df["tc_id"].tolist())

        if st.session_state.current_tc != selected_tc:
            st.session_state.current_tc = selected_tc
            st.session_state.response_json = None
            st.session_state.response_status_code = None
            st.session_state.dynamic_configs = {}
            st.session_state.header_configs = {}
            st.session_state.assertions = {}
            st.session_state.selected_status = 200
            st.session_state.save_to_collection = False
            st.session_state.collection_var_name = None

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
                except Exception:
                    st.session_state.response_json = {"error": response.text}
                    st.session_state.response_status_code = response.status_code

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
            render_assertion_ui(
                row, st.session_state.response_json, expected_status_from_excel)

            if st.session_state.assertions:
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
                    key="download_pre"
                )

                test_script = generate_postman_test(
                    st.session_state.assertions,
                    st.session_state.selected_status
                )
                st.markdown("### Test Script (kiểm tra response)")
                st.code(test_script, language="javascript")
                st.download_button(
                    "⬇️ Tải Test Script",
                    test_script,
                    file_name=f"{selected_tc}_test.js",
                    key="download_test"
                )

with tab2:
    st.subheader("🔗 Paste cURL Command")
    st.info("Dán lệnh cURL (từ Postman hoặc terminal) để tự động parse, chạy API và sinh script")

    # Text area luôn hiển thị
    curl_input = st.text_area(
        "Dán cURL command vào đây",
        height=200,
        placeholder="curl -X POST https://api.example.com/users \\\n  -H 'Authorization: Bearer eyJ...' \\\n  -H 'Content-Type: application/json' \\\n  -d '{\"name\": \"John\"}'",
        key="curl_input_area"
    )

    col1, col2 = st.columns(2)
    with col1:
        if st.button("Parse & Run cURL", key="parse_curl_btn"):
            if curl_input:
                try:
                    parsed = parse_curl_command(curl_input)
                    st.session_state.curl_parsed = parsed
                    st.session_state.curl_input = curl_input

                    response = requests.request(
                        method=parsed["method"],
                        url=parsed["url"],
                        headers=parsed["headers"],
                        json=parsed.get("json"),
                        data=parsed.get("data"),
                        timeout=15
                    )

                    st.session_state.curl_response = response
                    st.session_state.curl_response_json = response.json() if response.ok else response.text

                    st.success("Đã parse và chạy cURL thành công!")

                except Exception as e:
                    st.error(f"Lỗi khi parse/run cURL: {str(e)}")
            else:
                st.warning("Vui lòng dán cURL command")

    with col2:
        if "curl_input" in st.session_state:
            if st.button("Copy cURL Command", key="copy_curl_btn"):
                st.session_state.copied_curl = st.session_state.curl_input
                st.success("Đã copy cURL vào clipboard!")

    if "curl_parsed" in st.session_state:
        parsed = st.session_state.curl_parsed

        st.markdown("### Thông tin đã parse từ cURL")
        col1, col2 = st.columns(2)
        with col1:
            st.markdown("**Method:**")
            st.code(parsed["method"])
            st.markdown("**URL:**")
            st.code(parsed["url"])

        with col2:
            st.markdown("**Query Params:**")
            if "?" in parsed["url"]:
                params = parse_qs(urlparse(parsed["url"]).query)
                st.json(params)
            else:
                st.text("Không có query params")

        st.markdown("**Headers:**")
        st.json(parsed["headers"])

        st.markdown("**Body:**")
        if parsed["json"]:
            st.json(parsed["json"])
        elif parsed["data"]:
            st.code(parsed["data"])
        else:
            st.text("Không có body")

        if "curl_response" in st.session_state:
            st.markdown("### Response từ cURL")
            st.write("**Status Code:**",
                     st.session_state.curl_response.status_code)
            try:
                st.json(st.session_state.curl_response_json)
            except:
                st.text(st.session_state.curl_response_json)

        st.subheader("Postman Script từ cURL")
        pre_script = generate_pre_request_script(
            {"body": json.dumps(st.session_state.curl_parsed.get("json", {}))},
            {},  # dynamic_configs
            {}   # header_configs
        )
        st.code(pre_script, language="javascript")

        test_script = generate_postman_test(
            {"status_code": {"type": "equals",
                             "expected": st.session_state.curl_response.status_code}},
            st.session_state.curl_response.status_code
        )
        st.code(test_script, language="javascript")
