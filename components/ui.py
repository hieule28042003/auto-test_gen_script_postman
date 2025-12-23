# components/ui.py
import streamlit as st
import json
from components.utils import flatten_json, extract_fields, parse_headers


def render_dynamic_config(row, body_raw, body_type, selected_tc, df):
    """Giao diện cấu hình giá trị động cho Request Body"""
    st.subheader("🔧 Cấu hình giá trị động cho Request Body")
    st.info(
        "Chọn các trường bạn muốn thay đổi giá trị trước khi gửi request (pre-request)")

    if body_raw and body_type.lower() == "json":
        try:
            body_data = json.loads(body_raw)
            all_fields = extract_fields(body_data)

            existing_vars = {}
            dynamic_configs = {}

            for field in all_fields:
                try:
                    py_path = field.replace(".", "']['").replace("[", "'][")
                    if py_path.startswith("]"):
                        py_path = py_path[1:]
                    else:
                        py_path = f"['{py_path}']"
                    original_value = eval(f"body_data{py_path}", {
                                          "body_data": body_data})
                    original_display = f"`{original_value}` ({type(original_value).__name__})"
                except:
                    original_display = "N/A"

                with st.expander(f"Trường: {field}  |  Giá trị gốc: {original_display}", expanded=False):
                    col1, col2, col3 = st.columns([3, 3, 4])

                    with col1:
                        action = st.selectbox(
                            "Hành động",
                            ["Giữ nguyên", "Timestamp", "UUID", "Today",
                                "Random ID", "Random", "Lấy từ API khác"],
                            key=f"action_{selected_tc}_{field}"
                        )

                    # Chỉ khởi tạo config nếu action != Giữ nguyên
                    if action != "Giữ nguyên":
                        dynamic_configs[field] = {"action": action}

                    with col2:
                        if action == "Random":
                            random_type = st.selectbox(
                                "Loại random",
                                ["String (custom ký tự)",
                                 "Number (1-1000)", "UUID", "Timestamp"],
                                key=f"rand_type_{selected_tc}_{field}"
                            )
                            if random_type == "String (custom ký tự)":
                                random_length = st.number_input(
                                    "Số ký tự",
                                    min_value=1, max_value=100, value=10,
                                    key=f"rand_len_{selected_tc}_{field}"
                                )
                                dynamic_configs[field]["length"] = random_length

                            dynamic_configs[field]["random_type"] = random_type

                            save_random = st.checkbox(
                                "Lưu giá trị random này thành biến collection",
                                value=False,
                                key=f"save_random_{selected_tc}_{field}"
                            )
                            if save_random:
                                default_var = f"random_{field.replace('.', '_').replace('[', '').replace(']', '')}"
                                var_name = st.text_input(
                                    "Tên biến collection",
                                    value=default_var,
                                    key=f"var_name_random_{selected_tc}_{field}"
                                )
                                dynamic_configs[field]["var_name"] = var_name
                                dynamic_configs[field]["save_to_collection"] = True
                            else:
                                dynamic_configs[field]["save_to_collection"] = False

                        elif action == "Lấy từ API khác":
                            tc_options = [
                                f"{row['tc_id']} - {row['description']}" for _, row in df.iterrows()]
                            prev_tc_display = st.selectbox(
                                "Testcase trước",
                                options=tc_options,
                                key=f"prev_{selected_tc}_{field}"
                            )
                            prev_tc = prev_tc_display.split(" - ")[0]

                            prev_path = st.text_input(
                                "Đường dẫn JSON trong response",
                                value="data.id",
                                key=f"path_{selected_tc}_{field}"
                            )

                            suggested_vars = list(existing_vars.keys())
                            var_name = st.selectbox(
                                "Lưu vào biến",
                                options=[
                                    ""] + suggested_vars + [f"var_{field.replace('.', '_').replace('[', '').replace(']', '')}"],
                                key=f"var_{selected_tc}_{field}"
                            )
                            if var_name:
                                existing_vars[var_name] = True

                            dynamic_configs[field].update({
                                "prev_tc": prev_tc,
                                "path": prev_path,
                                "var": var_name
                            })

                    with col3:
                        st.markdown(f"**Giá trị gốc:** {original_display}")

            st.session_state.dynamic_configs = dynamic_configs

        except json.JSONDecodeError:
            st.error("Body không phải JSON hợp lệ, không thể liệt kê fields.")
    else:
        st.info("Không có body JSON để cấu hình.")


def render_header_config(headers_raw, body_type, selected_tc, df):
    """Giao diện cấu hình header động"""
    st.subheader("🔧 Cấu hình Header động (nếu cần)")

    headers = parse_headers(headers_raw, body_type)
    if headers:
        st.info("Các header hiện tại:")
        st.json(headers)

        header_configs = {}
        for header_key, header_value in headers.items():
            with st.expander(f"Header: {header_key}", expanded=False):
                col1, col2 = st.columns([3, 3])

                with col1:
                    action = st.selectbox(
                        "Hành động",
                        ["Giữ nguyên", "Lấy từ API khác", "Timestamp", "UUID"],
                        key=f"header_action_{selected_tc}_{header_key}"
                    )

                with col2:
                    if action == "Lấy từ API khác":
                        tc_options = [
                            f"{row['tc_id']} - {row['description']}" for _, row in df.iterrows()]
                        prev_tc_display = st.selectbox(
                            "Testcase trước",
                            options=tc_options,
                            key=f"header_prev_{selected_tc}_{header_key}"
                        )
                        prev_tc = prev_tc_display.split(" - ")[0]

                        prev_path = st.text_input(
                            "Đường dẫn JSON trong response",
                            value="access_token",
                            key=f"header_path_{selected_tc}_{header_key}"
                        )
                        var_name = st.text_input(
                            "Lưu vào biến",
                            value=f"var_{header_key.lower()}",
                            key=f"header_var_{selected_tc}_{header_key}"
                        )

                if action != "Giữ nguyên":
                    header_configs[header_key] = {"action": action}
                    if action == "Lấy từ API khác":
                        header_configs[header_key].update({
                            "prev_tc": prev_tc,
                            "path": prev_path,
                            "var": var_name
                        })

        st.session_state.header_configs = header_configs
    else:
        st.info("Không có header nào trong testcase.")


def render_assertion_ui(row, response_json, expected_status_from_excel):
    """Giao diện phần Assertion (kiểm tra response)"""
    st.subheader("✅ Chọn các kiểm tra (assertion)")

    flat = flatten_json(response_json)
    assertions = {}

    # Status Code
    st.markdown("### Kiểm tra mã trạng thái HTTP")
    real_status = st.session_state.response_status_code
    selected_status = st.selectbox(
        "Mã trạng thái mong đợi",
        options=[200, 201, 400, 401, 403, 404, 500, 502, 503],
        index=[200, 201, 400, 401, 403, 404, 500, 502,
               503].index(expected_status_from_excel)
        if expected_status_from_excel in [200, 201, 400, 401, 403, 404, 500, 502, 503] else 0,
        key="selected_status"
    )

    status_label = f"Status Code = {selected_status} (thực tế: {real_status})"
    status_code_checked = st.checkbox(
        status_label, value=True, key="chk_status_code")

    if status_code_checked:
        assertions["status_code"] = {
            "type": "equals", "expected": selected_status}

    # Body fields
    st.markdown("### Kiểm tra dữ liệu trong response")
    for key, value in flat.items():
        c1, c2, c3 = st.columns([4, 3, 4])

        with c1:
            checked = st.checkbox(key, key=f"chk_{key}")

        if checked:
            # Khởi tạo assertions[key] ngay khi check
            if key not in assertions:
                assertions[key] = {}

            with c2:
                assert_type = st.selectbox(
                    "Loại kiểm tra",
                    ["bằng giá trị", "tồn tại", "chứa"],
                    key=f"type_{key}"
                )

            with c3:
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

                # Checkbox lưu response field vào collection variable
                save_response = st.checkbox(
                    "Lưu giá trị này thành biến collection",
                    value=False,
                    key=f"save_response_{key}"
                )
                if save_response:
                    default_var = f"response_{key.replace('.', '_').replace('[', '').replace(']', '')}"
                    var_name = st.text_input(
                        "Tên biến collection",
                        value=default_var,
                        key=f"var_name_response_{key}"
                    )
                    assertions[key]["save_to_collection"] = True
                    assertions[key]["var_name"] = var_name
                else:
                    assertions[key]["save_to_collection"] = False

            assertions[key].update({
                "type": {"bằng giá trị": "equals", "tồn tại": "exists", "chứa": "contains"}[assert_type],
                "expected": expected if assert_type == "chứa" else value
            })

    st.session_state.assertions = assertions
