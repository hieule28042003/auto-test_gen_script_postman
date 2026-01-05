import os
import streamlit as st
import pandas as pd
import requests
import json
from urllib.parse import urlparse, parse_qs, urlencode

from components.utils import parse_curl_command, parse_headers,flatten_json, parse_body
from components.generators import (
    generate_postman_collection,
    generate_pre_request_script,
    generate_postman_test,
    generate_advanced_testcases_with_ai,
    generate_postman_test_from_ai_case,
    generate_testcases_from_swagger
)
from components.ui import render_dynamic_config, render_assertion_ui, render_header_config

st.set_page_config(
    page_title="API Testcase → Postman Script Generator", layout="wide")
st.title("API Testcase → Postman Script Generator")
# ====================== TỰ ĐỘNG DETECT SERVICE TỪ 9 SWAGGER FILES ======================
st.markdown("### 📂 Tự động detect service từ Swagger JSON")

# Quét tất cả file .json trong thư mục hiện tại (trừ collection nếu có)
current_dir = os.path.dirname(os.path.abspath(__file__))
json_files = [f for f in os.listdir(current_dir) if f.lower().endswith('.json') and "collection" not in f.lower()]

if json_files:
    st.info(f"🔍 Tìm thấy **{len(json_files)} service Swagger JSON** → Tool sẽ tự động chọn đúng service dựa trên URL bạn paste!")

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

    from urllib.parse import urlparse
    parsed = urlparse(url)
    path = parsed.path.lower()  # chuẩn hóa

    best_match = None
    best_file = None
    best_score = 0

    for file, swagger in st.session_state.all_swagger_files.items():
        paths = swagger.get("paths", {})
        for swagger_path in paths.keys():
            sp_lower = swagger_path.lower()
            if path == sp_lower and method.lower() in paths[swagger_path]:
                return swagger, file  # Match chính xác → trả ngay
            # Match gần (prefix hoặc chứa nhiều segment chung)
            if path.startswith(sp_lower) or sp_lower.startswith(path):
                common_segments = len(set(path.split("/")) & set(sp_lower.split("/")))
                if common_segments > best_score:
                    best_score = common_segments
                    best_match = swagger
                    best_file = file

    return best_match, best_file

# Lưu hàm detect vào session để dùng sau
st.session_state.detect_swagger_for_endpoint = detect_swagger_for_endpoint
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
    methods = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
    if st.session_state.editor.get("method", "GET") not in methods:
        st.session_state.editor["method"] = "GET"  # Hoặc "POST" nếu bạn muốn mặc định POST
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

# ==================== TAB 2: PASTE cURL + GEN AI (Giao diện giống Postman) ====================
with tab2:
    st.subheader("Paste cURL hoặc Chỉnh sửa Thủ công")
    # --------------------- Nút Clear Editor ---------------------
    if st.button("🗑️ Clear Editor (xóa sạch dữ liệu cũ)", type="secondary", key="clear_editor_btn"):
        st.session_state.editor = {
            "method": "GET",
            "url": "",
            "query_params": {},      # ← Đảm bảo có
            "headers": {},           # ← Đảm bảo có
            "body_type": "none",
            "body_formdata": {},     # ← Đảm bảo có
            "body_urlencoded": {},   # ← Đảm bảo có
            "body_raw": ""
        }
        keys_to_reset = ["assertions_curl", "selected_status_curl", "curl_response",
                         "curl_response_json", "response_status_code", "generated_testcases",
                         "formdata_types", "formdata_desc"]
        for key in keys_to_reset:
            if key in st.session_state:
                del st.session_state[key]
        if "editor_version" not in st.session_state:
            st.session_state.editor_version = 0
        st.session_state.editor_version += 1
        st.success("Đã xóa sạch editor và dữ liệu liên quan!")
        st.rerun()

    # --------------------- Paste cURL ---------------------
    curl_input = st.text_area(
        "## Paste cURL command vào đây (sau khi paste, ấn ra ngoài để tự động parse)",
        height=150,
        key="curl_input_area",
        placeholder="curl 'https://app.easypos.vn/...' -H 'Authorization: Bearer ...' ..."
    )

    # TỰ ĐỘNG PARSE KHI CURL_INPUT THAY ĐỔI (không cần nút)
    if st.button("Parse cURL & Fill Editor", type="primary", key="parse_fill_btn"):
        if curl_input.strip():
            try:
                parsed = parse_curl_command(curl_input)

                # Tách query params từ URL nếu có
                base_url = parsed["url"]
                query_params = {}
                if "?" in parsed["url"]:
                    base_url, query_str = parsed["url"].split("?", 1)
                    from urllib.parse import parse_qs
                    parsed_qs = parse_qs(query_str)
                    query_params = {k: v[0] if len(v) == 1 else v for k, v in parsed_qs.items()}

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
                    st.session_state.editor["body_raw"] = json.dumps(parsed["json"], ensure_ascii=False, indent=2)
                    st.session_state.editor["body_type"] = "raw"
                elif parsed.get("data"):
                    st.session_state.editor["body_raw"] = parsed["data"]
                    st.session_state.editor["body_type"] = "raw"

                if "editor_version" not in st.session_state:
                    st.session_state.editor_version = 0
                st.session_state.editor_version += 1

                st.success("Parse cURL thành công! Dữ liệu đã được điền vào các tab bên dưới 🟢")
                st.rerun()
            except Exception as e:
                st.error(f"Lỗi khi parse cURL: {e}")
        else:
            st.warning("Vui lòng paste một lệnh cURL hợp lệ")


    # --------------------- Request Editor giống Postman ---------------------
    st.markdown("### Request Editor")

    # Dòng Method + URL + Send
    col_method, col_url, col_spacer, col_send = st.columns([1, 5, 1, 1.2])
    with col_method:
        st.session_state.editor["method"] = st.selectbox(
            "Method",
            ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
            index=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"].index(st.session_state.editor["method"]),
            key=f"method_{st.session_state.editor_version}"
        )

    with col_url:
        st.session_state.editor["url"] = st.text_input(
            "URL",
            value=st.session_state.editor["url"],
            key=f"url_{st.session_state.editor_version}",
            placeholder="https://api.example.com/api/users"
        )

    with col_send:
        if st.button("Send ➤", type="primary", width='stretch', key="run_curl_btn"):
            try:
                # Build full URL với query params
                full_url = st.session_state.editor["url"].strip()
                if st.session_state.editor["query_params"]:
                    from urllib.parse import urlencode
                    full_url += ("?" if "?" not in full_url else "&") + urlencode(st.session_state.editor["query_params"], doseq=True)

                headers = st.session_state.editor["headers"].copy()
                body_type = st.session_state.editor["body_type"]

                kwargs = {
                    "method": st.session_state.editor["method"].upper(),
                    "url": full_url,
                    "headers": headers,
                    "timeout": 60  # Tăng timeout vì upload file có thể lâu
                }

                has_file = False  # Đánh dấu có field nào là file không

                # XỬ LÝ BODY THEO TYPE
                if body_type == "none":
                    pass

                elif body_type == "form-data":
                    form_data_dict = st.session_state.editor["body_formdata"].copy()
                    
                    files = {}
                    data = {}

                    for key, item in form_data_dict.items():
                        field_type = item.get("type", "Text")

                        if field_type == "File":
                            uploaded_file = item.get("uploaded_file")

                            if uploaded_file is not None:
                                # Dùng UploadedFile object trực tiếp từ Streamlit
                                files[key] = (
                                    uploaded_file.name,
                                    uploaded_file.getvalue(),
                                    uploaded_file.type or 'application/octet-stream'
                                )
                            else:
                                # Nếu không có file → gửi file rỗng (tùy API)
                                files[key] = ('', '', 'application/octet-stream')
                        else:
                            # Text field
                            data[key] = item.get("value", "")

                    if files:
                        kwargs["files"] = files
                    if data:
                        kwargs["data"] = data

                    # Không cần set Content-Type → requests tự sinh boundary

                    # Quan trọng: Xóa Content-Type để requests tự sinh boundary
                    headers.pop("Content-Type", None)
            
                elif body_type == "x-www-form-urlencoded":
                    from urllib.parse import urlencode
                    kwargs["data"] = urlencode(st.session_state.editor["body_urlencoded"])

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

                # Thực thi request
                response = requests.request(**kwargs)

                # Đóng file nếu có mở
                if 'files' in kwargs:
                    for f in kwargs["files"].values():
                        if hasattr(f, 'close'):
                            f.close()

                # Lưu response
                st.session_state.curl_response = response
                st.session_state.response_status_code = response.status_code

                # Parse response body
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

                st.success(f"Thành công! Status code: **{response.status_code}**")
                if has_file:
                    st.info("File đã được gửi dưới dạng multipart/form-data (có binary)")
                st.rerun()

            except Exception as e:
                st.error(f"Lỗi khi gửi request: {e}")
                import traceback
                st.code(traceback.format_exc())

    # Tabs giống Postman
    tab_params, tab_headers, tab_body = st.tabs(["Query Params", "Headers", "Body"])

        # --------------------- Query Params ---------------------
    with tab_params:
        st.markdown("**Query Parameters**")

        # ĐẢM BẢO query_params luôn tồn tại (fix KeyError)
        if "query_params" not in st.session_state.editor:
            st.session_state.editor["query_params"] = {}

        # Tạo DataFrame từ dict, nếu rỗng thì tạo khung trống
        query_params = st.session_state.editor["query_params"]
        if query_params:
            params_df = pd.DataFrame({
                "Key": list(query_params.keys()),
                "Value": list(query_params.values())
            })
        else:
            params_df = pd.DataFrame(columns=["Key", "Value"])

        edited_params = st.data_editor(
            params_df,
            num_rows="dynamic",
            width='stretch',
            column_config={
                "Key": st.column_config.TextColumn("Key", required=True),
                "Value": st.column_config.TextColumn("Value")
            },
            key=f"params_editor_{st.session_state.editor_version}"
        )

        # Chuyển lại về dict, bỏ các row trống hoặc key rỗng
        new_params = {}
        for _, row in edited_params.iterrows():
            key = str(row["Key"]).strip() if pd.notna(row["Key"]) else ""
            if key:
                value = str(row["Value"]) if pd.notna(row["Value"]) else ""
                new_params[key] = value

        st.session_state.editor["query_params"] = new_params

    # --------------------- Headers ---------------------
    with tab_headers:
        st.markdown("**Headers**")

        if "headers" not in st.session_state.editor:
            st.session_state.editor["headers"] = {}

        headers = st.session_state.editor["headers"]
        if headers:
            headers_df = pd.DataFrame({
                "Key": list(headers.keys()),
                "Value": list(headers.values())
            })
        else:
            headers_df = pd.DataFrame(columns=["Key", "Value"])

        edited_headers = st.data_editor(
            headers_df,
            num_rows="dynamic",
            width='stretch',
            column_config={
                "Key": st.column_config.TextColumn("Key", required=True),
                "Value": st.column_config.TextColumn("Value")
            },
            key=f"headers_editor_{st.session_state.editor_version}"
        )

        new_headers = {}
        for _, row in edited_headers.iterrows():
            key = str(row["Key"]).strip() if pd.notna(row["Key"]) else ""
            if key:
                value = str(row["Value"]) if pd.notna(row["Value"]) else ""
                new_headers[key] = value

        st.session_state.editor["headers"] = new_headers

        # --------------------- Body ---------------------
    with tab_body:
        # ĐẢM BẢO editor tồn tại và có các key cần thiết (fix tất cả KeyError)
        if "editor" not in st.session_state:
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
        elif "body_type" not in st.session_state.editor:
            st.session_state.editor["body_type"] = "none"
        elif "body_formdata" not in st.session_state.editor:
            st.session_state.editor["body_formdata"] = {}
        elif "body_urlencoded" not in st.session_state.editor:
            st.session_state.editor["body_urlencoded"] = {}
        elif "body_raw" not in st.session_state.editor:
            st.session_state.editor["body_raw"] = ""

        # Lấy body_type hiện tại (mặc định "none" nếu chưa có)
        current_body_type = st.session_state.editor.get("body_type", "none")

        # Danh sách options cố định
        body_options = ["none", "form-data", "x-www-form-urlencoded", "raw"]

        # Radio button – dùng try/except hoặc get() để tránh crash
        body_type = st.radio(
            "Body",
            options=body_options,
            index=body_options.index(current_body_type),
            horizontal=True,
            key=f"body_type_radio_{st.session_state.editor_version}"
        )

        # Cập nhật ngay vào session_state
        st.session_state.editor["body_type"] = body_type

        # Nội dung theo loại body
        if body_type == "none":
            st.info("No body")

        elif body_type == "form-data":
            st.markdown("**multipart/form-data**")

            # Lấy dữ liệu hiện tại
            form_data_dict = st.session_state.editor.get("body_formdata", {})

            if form_data_dict:
                # Chuyển sang DataFrame để edit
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
                form_df = pd.DataFrame(columns=["Key", "Value", "Type", "Description"])

            # Data editor với thêm cột Description (tùy chọn)
            edited_form = st.data_editor(
                form_df,
                num_rows="dynamic",
                width='stretch',
                column_config={
                    "Key": st.column_config.TextColumn("Key", required=True),
                    "Value": st.column_config.TextColumn("Value"),
                    "Type": st.column_config.SelectboxColumn(
                        "Type",
                        options=["Text", "File"],
                        required=True
                    ),
                    "Description": st.column_config.TextColumn("Description", help="Mô tả field (tùy chọn)")
                },
                key=f"form_editor_{st.session_state.editor_version}"
            )

            # Container để hiển thị file uploader động (dưới bảng)
            uploader_container = st.container()

            # Xử lý dữ liệu sau khi edit
            new_form = {}
            with uploader_container:
                for idx, row in edited_form.iterrows():
                    key = str(row["Key"]).strip()
                    if not key:
                        continue

                    field_type = row["Type"]
                    desc = row.get("Description", "")

                    if field_type == "Text":
                        value = str(row["Value"]) if pd.notna(row["Value"]) else ""
                        new_form[key] = {
                            "value": value,
                            "type": "Text",
                            "desc": desc
                        }
                    else:  # File
                        # Hiển thị file uploader cho từng field File
                        st.markdown(f"**Upload file cho field: `{key}`**")
                        uploaded_file = st.file_uploader(
                            f"Chọn file cho {key}",
                            key=f"uploader_{st.session_state.editor_version}_{idx}_{key}",
                            label_visibility="collapsed"
                        )

                        if uploaded_file is not None:
                            # Lưu file tạm vào session_state để dùng khi Send
                            file_key = f"uploaded_file_{idx}_{key}"
                            st.session_state[file_key] = uploaded_file

                            new_form[key] = {
                                "value": uploaded_file.name,  # hiển thị tên file
                                "type": "File",
                                "desc": desc,
                                "uploaded_file": uploaded_file  # tham chiếu thực
                            }
                            st.success(f"✅ Đã chọn: {uploaded_file.name} ({uploaded_file.size} bytes)")
                        else:
                            # Nếu chưa upload → giữ trạng thái cũ nếu có
                            old_item = form_data_dict.get(key, {})
                            if old_item.get("type") == "File" and "uploaded_file" in old_item:
                                new_form[key] = old_item
                                st.info(f"Đang dùng file đã upload trước: {old_item['value']}")
                            else:
                                new_form[key] = {
                                    "value": "",
                                    "type": "File",
                                    "desc": desc
                                }
                                st.warning("Chưa chọn file")

            st.session_state.editor["body_formdata"] = new_form

            st.caption("💡 **Text**: Gửi dưới dạng text thường.")
            st.caption("💡 **File**: Upload file trực tiếp từ trình duyệt → tự động gửi multipart.")

        elif body_type == "x-www-form-urlencoded":
            st.markdown("**x-www-form-urlencoded**")

            urlencoded = st.session_state.editor["body_urlencoded"]
            if urlencoded:
                urlenc_df = pd.DataFrame({
                    "Key": list(urlencoded.keys()),
                    "Value": list(urlencoded.values())
                })
            else:
                urlenc_df = pd.DataFrame(columns=["Key", "Value"])

            edited_urlenc = st.data_editor(
                urlenc_df,
                num_rows="dynamic",
                width='stretch',
                column_config={
                    "Key": st.column_config.TextColumn("Key", required=True),
                    "Value": st.column_config.TextColumn("Value")
                },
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

            # Tự động đoán language từ Content-Type
            lang = "json"
            content_type = st.session_state.editor["headers"].get("Content-Type", "").lower()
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
    if "curl_response" in st.session_state:
        response = st.session_state.curl_response
        st.markdown("### 📩 Response")
        col_status, col_time = st.columns([2, 3])
        with col_status:
            st.metric("Status Code", response.status_code)
        with col_time:
            st.caption(f"Time: {response.elapsed.total_seconds():.2f}s")

        # st.write("**Headers:**")
        # st.json(dict(response.headers), expanded=False)

        st.markdown("### Response Body")
        if "curl_response_json" in st.session_state:
            if st.session_state.is_json_response:
                st.json(st.session_state.curl_response_json)
            else:
                st.code(st.session_state.curl_response_json, language=None)
        else:
            st.info("Chưa có response. Hãy bấm **Send** để thực thi request.")
    else:
        st.info("Bấm **Send** để xem response.")
    # ====================== GEN TESTCASE (KẾT HỢP SWAGGER + AI THÔNG MINH) ======================
    st.markdown("### Gen Testcase")

    col_gen, col_info = st.columns([2, 3])

    with col_gen:
        if st.button("Gen Testcase", type="primary", key="gen_btn_curl"):
            if "curl_response" not in st.session_state:
                st.warning("Vui lòng bấm **Send** trước để có response thực tế!")
                st.stop()

            # Chuẩn bị prompt tăng cường từ Swagger (đây là phần "tuyệt vời hơn")
            # TỰ ĐỘNG DETECT SERVICE VÀ BƠM SCHEMA VÀO AI
            enhanced_prompt = ""
            detected_swagger = None
            detected_file = None

            full_url = st.session_state.editor.get("url", "").strip()
            method = st.session_state.editor.get("method", "GET").lower()

            if full_url and hasattr(st.session_state, "detect_swagger_for_endpoint"):
                detected_swagger, detected_file = st.session_state.detect_swagger_for_endpoint(full_url, method)

            if detected_swagger:
                st.success(f"✅ Tự động detect: Endpoint thuộc **{detected_file}** → AI dùng schema chính xác để sinh testcase siêu chất lượng!")

                path = urlparse(full_url).path.lower()
                operation = None
                for p in detected_swagger['paths']:
                    if p.lower() == path and method in detected_swagger['paths'][p]:
                        operation = detected_swagger['paths'][p][method]
                        break

                if operation:
                    enhanced_prompt = "\n--- SWAGGER SCHEMA CHI TIẾT TỪ SERVICE NÀY (TUÂN THỦ CHÍNH XÁC) ---\n"
                    info = detected_swagger.get("info", {})
                    title = info.get("title", detected_file)
                    enhanced_prompt += f"Service: {title}\n\n"

                    if operation.get("summary") or operation.get("description"):
                        enhanced_prompt += f"Description: {operation.get('summary') or operation.get('description')}\n\n"

                    # Request Body
                    request_body = operation.get("requestBody", {})
                    if request_body.get("content", {}).get("application/json"):
                        schema = request_body["content"]["application/json"].get("schema", {})
                        enhanced_prompt += "REQUEST BODY SCHEMA:\n" + json.dumps(schema, indent=2, ensure_ascii=False) + "\n\n"

                    # Parameters
                    parameters = operation.get("parameters", [])
                    if parameters:
                        enhanced_prompt += "PARAMETERS:\n"
                        for p in parameters:
                            required = " (required)" if p.get("required") else ""
                            enhanced_prompt += f"- {p['name']} ({p['in']}){required}: {p.get('schema', {})} {p.get('description', '')}\n"
                        enhanced_prompt += "\n"

                    # Response
                    if "200" in operation.get("responses", {}):
                        resp = operation["responses"]["200"]
                        if resp.get("content", {}).get("application/json"):
                            schema = resp["content"]["application/json"].get("schema", {})
                            enhanced_prompt += "EXPECTED RESPONSE (200 OK):\n" + json.dumps(schema, indent=2, ensure_ascii=False) + "\n"

                    enhanced_prompt += "\nHÃY SINH TESTCASE TUÂN THỦ CHÍNH XÁC SCHEMA, ĐẶC BIỆT LÀ REQUIRED, TYPE, FORMAT, MIN/MAX, ENUM... VÀ THÊM CASE SÁNG TẠO!\n"
            else:
                st.info("Không tìm thấy endpoint trong 9 service Swagger → AI sinh dựa trên request/response thực tế")

            # Gọi AI với enhanced_prompt (giữ nguyên phần gọi API như cũ, chỉ thêm extra_prompt=enhanced_prompt)

            # Gọi AI với prompt được tăng cường bởi Swagger
            selected_model_name = st.session_state.get("ai_model_select", "Gemini 3 Pro Preview (Thinking)")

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
                st.error(f"Không tìm thấy API key cho {selected_model_name}")
                st.stop()

            with st.spinner(f"{selected_model_name} đang sinh testcase ..."):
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

                # Gọi AI với extra_prompt (yêu cầu bạn đã thêm extra_prompt vào hàm generate_advanced_testcases_with_ai)
                testcases = generate_advanced_testcases_with_ai(
                    request_info=request_info,
                    response_info=response_info,
                    api_key=api_key,
                    model=model,
                    extra_prompt=enhanced_prompt  # ← Đây là phần làm AI "tuyệt vời hơn"
                )

                if testcases:
                    st.session_state.generated_testcases = testcases
                    source = "Swagger + AI" if enhanced_prompt else "AI"
                    st.success(f"✅ {source} đã sinh **{len(testcases)} testcase** đa dạng và chính xác!")
                    st.balloons()
                else:
                    st.error("Không sinh được testcase nào.")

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

    # ====================== HIỂN THỊ DANH SÁCH TESTCASE ======================
    if "generated_testcases" in st.session_state and st.session_state.generated_testcases:
        testcases = st.session_state.generated_testcases
        source = "Swagger + AI" if 'enhanced_prompt' in locals() and enhanced_prompt else "AI"
        st.markdown(f"### 📋 Danh sách **{len(testcases)} testcase** từ {source}")

        for i, tc in enumerate(testcases):
            tc_name = tc.get('name', f'Testcase {i+1}')
            tc_desc = tc.get('description', 'No description')
            tc_type = tc.get('type', 'Unknown')

            badge_color = {
                "Positive": "🟢",
                "Negative": "🔴",
                "Validation": "🟡",
                "Edge": "🟠",
                "Security": "⚫"
            }.get(tc_type, "🔵")

            with st.expander(f"{badge_color} {tc_name} - {tc_desc}", expanded=False):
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
                        body_json_str = json.dumps(full_body, indent=2, ensure_ascii=False)
                        st.code(body_json_str, language="json")
                        st.download_button(
                            label="Download Body JSON",
                            data=body_json_str,
                            file_name=f"{tc_name.replace(' ', '_')}_body.json",
                            mime="application/json",
                            key=f"dl_body_{i}"
                        )

                    # Gen cURL hoàn chỉnh
                    curl_parts = ["curl -X", st.session_state.editor["method"].upper()]
                    curl_parts.append(f"'{st.session_state.editor['url']}'")
                    for h_key, h_val in full_headers.items():
                        escaped_val = str(h_val).replace("'", "'\\''")
                        curl_parts.append(f"-H '{h_key}: {escaped_val}'")
                    if full_body:
                        escaped_body = json.dumps(full_body, ensure_ascii=False).replace("'", "'\\''")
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
                    script = generate_postman_test_from_ai_case(tc, st.session_state.curl_response_json)
                    st.code(script, language="javascript")
                    st.download_button(
                        "⬇ Tải Script",
                        script,
                        file_name=f"{tc_type}_{i+1}_{tc.get('name', 'test').replace(' ', '_')}.js",
                        mime="text/javascript",
                        key=f"dl_ai_script_{i}"
                    )

        # Nút Export Postman Collection
        num_cases = len(testcases)

        # Lấy tên endpoint an toàn cho file name
        current_url = st.session_state.editor.get("url", "")
        if current_url:
            from urllib.parse import urlparse
            parsed_url = urlparse(current_url)
            endpoint_name = parsed_url.path.strip("/").split("/")[-1] or "endpoint"
        else:
            endpoint_name = "unknown"

        collection_file_name = f"Generated_{st.session_state.editor.get('method', 'GET').upper()}_{endpoint_name}_{num_cases}_cases.json"

        if st.button(f"🚀 Export Postman Collection ({num_cases} Testcases)", type="primary", use_container_width=True):
            with st.spinner(f"Đang tạo Postman Collection với {num_cases} request..."):
                collection = generate_postman_collection(
                    testcases=testcases,
                    base_method=st.session_state.editor["method"],
                    base_url=st.session_state.editor["url"],
                    base_headers=st.session_state.editor["headers"],
                    response_sample=st.session_state.curl_response_json,
                    request_body_sample=st.session_state.editor.get("body_raw", {}),
                    api_key=st.session_state.get("ai_api_key"),
                    model=st.session_state.get("ai_model")
                )

                collection_json = json.dumps(collection, indent=2, ensure_ascii=False)

                st.download_button(
                    label=f"⬇️ Tải Postman Collection ({num_cases} requests).json",
                    data=collection_json,
                    file_name=collection_file_name,
                    mime="application/json",
                    use_container_width=True
                )

                st.success(f"✅ Đã tạo xong Collection với {num_cases} request! Import vào Postman và chạy ngay.")
                st.balloons()

    # # ====================== CẤU HÌNH THỦ CÔNG & SCRIPT CŨ ======================
    # st.subheader("Cấu hình thủ công & Generate Script")
    # body_raw_dummy = st.session_state.editor.get(
    #     "json") or st.session_state.editor.get("data") or ""
    # row_dummy = {"body": body_raw_dummy}

    # render_dynamic_config(row_dummy, body_raw_dummy,
    #                         "json", "cURL", pd.DataFrame())
    # render_assertion_ui(row_dummy, st.session_state.get(
    #     "curl_response_json"), 200, prefix="curl")

    # assertions_current = st.session_state.get("assertions_curl", {})
    # if assertions_current:
    #     st.subheader("📜 Postman Scripts (từ assertion thủ công)")
    #     pre_script = generate_pre_request_script(
    #         row_dummy, st.session_state.dynamic_configs, st.session_state.header_configs)
    #     st.markdown("### Pre-request Script")
    #     st.code(pre_script, language="javascript")

    #     test_script = generate_postman_test(
    #         assertions_current, st.session_state.get("selected_status_curl", 200))
    #     st.markdown("### Test Script")
    #     st.code(test_script, language="javascript")
    
    # ====================== CẤU HÌNH THỦ CÔNG & GENERATE SCRIPT ======================
    st.subheader("🔧 Cấu hình thủ công & Generate Postman Script")

    body_raw_dummy = st.session_state.editor.get("body_raw", "")
    row_dummy = {"body": body_raw_dummy}

    render_dynamic_config(row_dummy, body_raw_dummy, "json", "cURL", pd.DataFrame())
    render_assertion_ui(row_dummy, st.session_state.get("curl_response_json"), 200, prefix="curl")

    # Luôn hiển thị Pre-request Script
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

    # Test Script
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