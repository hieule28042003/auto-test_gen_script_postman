import streamlit as st
import pandas as pd
import requests
import json
import os

st.set_page_config(
    page_title="API Testcase → Postman Generator", layout="wide")
st.title("🧪 API Testcase → Postman Script Generator")

# ----------------------
# Utils
# ----------------------


def flatten_json(data, parent_key=""):
    items = {}
    if isinstance(data, dict):
        for k, v in data.items():
            new_key = f"{parent_key}.{k}" if parent_key else k
            if isinstance(v, dict):
                items.update(flatten_json(v, new_key))
            else:
                items[new_key] = v
    elif isinstance(data, list):
        for i, v in enumerate(data):
            new_key = f"{parent_key}[{i}]"
            if isinstance(v, dict):
                items.update(flatten_json(v, new_key))
            else:
                items[new_key] = v
    return items


def generate_postman_test(assertions, selected_status):
    lines = ["const res = pm.response.json();", ""]

    if "status_code" in assertions:
        lines += [
            f'pm.test("Mã trạng thái HTTP = {selected_status}", function () {{',
            f'    pm.response.to.have.status({selected_status});',
            '});',
            ""
        ]

    for path, rule in assertions.items():
        if path == "status_code":
            continue

        js_path = "res" + \
            "".join([f"?.{p}" if not p.startswith(
                "[") else p for p in path.split(".")])

        if rule["type"] == "equals":
            expected = rule["expected"]
            if isinstance(expected, str):
                expected_js = f'"{expected}"'
            elif isinstance(expected, bool):
                expected_js = "true" if expected else "false"
            elif isinstance(expected, (int, float)):
                expected_js = str(expected)
            else:
                expected_js = json.dumps(
                    expected, ensure_ascii=False, indent=None)

            lines += [
                f'pm.test("{path} bằng giá trị mong đợi", function () {{',
                f'    pm.expect({js_path}).to.eql({expected_js});',
                "});", ""
            ]

        elif rule["type"] == "exists":
            lines += [
                f'pm.test("{path} tồn tại", function () {{',
                f'    pm.expect({js_path}).to.exist;',
                "});", ""
            ]

        elif rule["type"] == "contains":
            expected = rule["expected"]
            if isinstance(expected, str):
                lines += [
                    f'pm.test("{path} chứa chuỗi mong đợi", function () {{',
                    f'    pm.expect({js_path}).to.include("{expected}");',
                    "});", ""
                ]
            else:
                expected_js = json.dumps(expected, ensure_ascii=False)
                lines += [
                    f'pm.test("{path} chứa giá trị mong đợi", function () {{',
                    f'    pm.expect({js_path}).to.include({expected_js});',
                    "});", ""
                ]

    return "\n".join(lines)


def parse_headers(headers_raw, body_type):
    headers = {}
    if headers_raw and isinstance(headers_raw, str):
        try:
            headers = json.loads(headers_raw)
        except:
            pass
    if body_type == "form-data":
        headers.pop("Content-Type", None)
    return headers


def parse_body(body_type, body_raw):
    if not body_raw:
        return None, None

    if body_type == "json":
        return "json", json.loads(body_raw)

    if body_type == "x-www-form-urlencoded":
        return "data", json.loads(body_raw)

    if body_type == "raw":
        return "data", body_raw

    if body_type == "form-data":
        data = {}
        files = {}
        body = json.loads(body_raw)
        for k, v in body.items():
            if isinstance(v, str) and v.startswith("@"):
                file_path = v[1:]
                if not os.path.exists(file_path):
                    st.error(f"❌ File không tồn tại: {file_path}")
                    st.stop()
                files[k] = open(file_path, "rb")
            else:
                data[k] = str(v)
        return "form-data", (data, files)

    return None, None


# ----------------------
# Upload & Load Data
# ----------------------
uploaded_file = st.file_uploader("📥 Upload file Excel testcase", type=["xlsx"])
if not uploaded_file:
    st.stop()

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

# ----------------------
# Session State Initialization
# ----------------------
if "current_tc" not in st.session_state:
    st.session_state.current_tc = None

if "response_json" not in st.session_state:
    st.session_state.response_json = None

if "response_status_code" not in st.session_state:
    st.session_state.response_status_code = None

# ----------------------
# Select Testcase
# ----------------------
selected_tc = st.selectbox("🎯 Chọn testcase", df["tc_id"].tolist())

# Reset response khi chọn testcase mới
if st.session_state.current_tc != selected_tc:
    st.session_state.current_tc = selected_tc
    st.session_state.response_json = None
    st.session_state.response_status_code = None

row = df[df["tc_id"] == selected_tc].iloc[0]

method = row["method"]
endpoint = row["endpoint"]
expected_status_from_excel = row["expected_status"]
body_type = str(row.get("body_type", "")).lower()
headers_raw = row.get("headers")
body_raw = row.get("body")

# ----------------------
# Run API
# ----------------------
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

# Hiển thị response JSON ngay cả khi không ấn button (nếu đã chạy trước đó)
if st.session_state.response_json is not None:
    st.write("**Kết quả API (lưu trong session):**")
    st.write("**Mã trạng thái HTTP:**", st.session_state.response_status_code)
    st.json(st.session_state.response_json)

    # Nút xóa response nếu muốn
    if st.button("🗑️ Xóa kết quả hiện tại"):
        st.session_state.response_json = None
        st.session_state.response_status_code = None
        st.rerun()

# ----------------------
# Assertion UI
# ----------------------
if st.session_state.response_json is None:
    st.info("Vui lòng chạy API để xem kết quả và tạo assertion.")
    st.stop()

st.subheader("✅ Chọn các kiểm tra (assertion)")

flat = flatten_json(st.session_state.response_json)
assertions = {}

# Status Code
st.markdown("### Kiểm tra mã trạng thái HTTP")
real_status = st.session_state.response_status_code

selected_status = st.selectbox(
    "Mã trạng thái mong đợi",
    options=[200, 201, 400, 401, 403, 404, 500, 502, 503],
    index=[200, 201, 400, 401, 403, 404, 500, 502, 503].index(expected_status_from_excel) if expected_status_from_excel in [
        200, 201, 400, 401, 403, 404, 500, 502, 503] else 0,
    key="selected_status"
)

status_label = f"Status Code = {selected_status} (thực tế: {real_status})"
status_code_checked = st.checkbox(
    status_label, value=True, key="chk_status_code")

if status_code_checked:
    assertions["status_code"] = {"type": "equals", "expected": selected_status}

# Body fields
st.markdown("### Kiểm tra dữ liệu trong response")
for key, value in flat.items():
    c1, c2, c3 = st.columns([4, 3, 3])

    with c1:
        checked = st.checkbox(key, key=f"chk_{key}")

    if checked:
        with c2:
            assert_type = st.selectbox(
                "Loại kiểm tra",
                ["bằng giá trị", "tồn tại", "chứa"],
                key=f"type_{key}"
            )

        with c3:
            real_type = type(value).__name__
            if assert_type == "bằng giá trị":
                st.text_input(
                    "Giá trị thực tế",
                    value=str(value),
                    disabled=True,
                    key=f"val_{key}"
                )
                expected = value
            elif assert_type == "chứa":
                expected = st.text_input(
                    "Chứa chuỗi",
                    value=str(value) if isinstance(value, str) else "",
                    key=f"exp_{key}"
                )
            else:
                expected = None

        assertions[key] = {
            "type": {"bằng giá trị": "equals", "tồn tại": "exists", "chứa": "contains"}[assert_type],
            "expected": expected if assert_type == "chứa" else value
        }

# ----------------------
# Generate Script
# ----------------------
if assertions:
    st.subheader("📜 Script Test Postman")
    script = generate_postman_test(assertions, selected_status)
    st.code(script, language="javascript")

    st.download_button(
        "⬇️ Tải script test.js",
        script,
        file_name=f"{selected_tc}_test.js"
    )
