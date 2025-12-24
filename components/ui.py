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
            # Parse body_raw (string hoặc dict)
            if isinstance(body_raw, str):
                body_data = json.loads(body_raw)
            else:
                body_data = body_raw

            all_fields = extract_fields(body_data)
            dynamic_configs = st.session_state.get("dynamic_configs", {})

            for field in all_fields:
                # Lấy giá trị thực tế theo path
                current = body_data
                parts = field.replace("[", ".[").split(".")
                value = None
                try:
                    for part in parts:
                        if part.startswith("[") and part.endswith("]"):
                            idx = int(part[1:-1])
                            current = current[idx]
                        else:
                            current = current[part]
                    value = current
                except Exception:
                    value = None

                # Hiển thị giá trị gốc
                if value is None:
                    original_display = "null"
                elif isinstance(value, (list, dict)):
                    original_display = json.dumps(
                        value, ensure_ascii=False, indent=2)
                else:
                    original_display = f"`{value}` ({type(value).__name__})"

                with st.expander(f"Trường: {field}  |  Giá trị gốc: {original_display}", expanded=False):
                    col1, col2, col3 = st.columns([3, 3, 4])

                    with col1:
                        current_action = dynamic_configs.get(
                            field, {}).get("action", "Giữ nguyên")
                        action = st.selectbox(
                            "Hành động",
                            ["Giữ nguyên", "Timestamp", "UUID", "Today",
                                "Random ID", "Random", "Lấy từ API khác"],
                            index=["Giữ nguyên", "Timestamp", "UUID", "Today", "Random ID",
                                   "Random", "Lấy từ API khác"].index(current_action),
                            key=f"action_{selected_tc}_{field}"
                        )

                    if action != "Giữ nguyên":
                        if field not in dynamic_configs:
                            dynamic_configs[field] = {}
                        dynamic_configs[field]["action"] = action

                    with col2:
                        if action == "Random":
                            current_random_type = dynamic_configs.get(field, {}).get(
                                "random_type", "String (custom ký tự)")
                            random_type = st.selectbox(
                                "Loại random",
                                ["String (custom ký tự)",
                                 "Number (1-1000)", "UUID", "Timestamp"],
                                index=["String (custom ký tự)", "Number (1-1000)",
                                       "UUID", "Timestamp"].index(current_random_type),
                                key=f"rand_type_{selected_tc}_{field}"
                            )
                            dynamic_configs[field]["random_type"] = random_type

                            if random_type == "String (custom ký tự)":
                                current_length = dynamic_configs.get(
                                    field, {}).get("length", 10)
                                random_length = st.number_input(
                                    "Số ký tự",
                                    min_value=1, max_value=100, value=current_length,
                                    key=f"rand_len_{selected_tc}_{field}"
                                )
                                dynamic_configs[field]["length"] = random_length

                            current_save = dynamic_configs.get(
                                field, {}).get("save_to_collection", False)
                            save_random = st.checkbox(
                                "Lưu giá trị random này thành biến collection",
                                value=current_save,
                                key=f"save_random_{selected_tc}_{field}"
                            )
                            if save_random:
                                default_var = f"random_{field.replace('.', '_').replace('[', '').replace(']', '')}"
                                current_var_name = dynamic_configs.get(
                                    field, {}).get("var_name", default_var)
                                var_name = st.text_input(
                                    "Tên biến collection",
                                    value=current_var_name,
                                    key=f"var_name_random_{selected_tc}_{field}"
                                )
                                dynamic_configs[field]["var_name"] = var_name
                                dynamic_configs[field]["save_to_collection"] = True
                            else:
                                dynamic_configs[field]["save_to_collection"] = False

                        elif action == "Lấy từ API khác":
                            # Bạn có thể thêm phần này nếu cần, hiện tại bỏ qua để đơn giản
                            pass

                    with col3:
                        st.markdown(f"**Giá trị gốc:**")
                        st.code(original_display, language="json" if isinstance(
                            value, (list, dict)) else None)

            st.session_state.dynamic_configs = dynamic_configs

        except json.JSONDecodeError as e:
            st.error(f"Body không phải JSON hợp lệ: {e}")
        except Exception as e:
            st.error(f"Lỗi khi xử lý body: {e}")
    else:
        st.info("Không có body JSON để cấu hình.")


def render_header_config(headers_raw, body_type, selected_tc, df):
    st.subheader("🔧 Cấu hình Header động (nếu cần)")

    headers = parse_headers(headers_raw, body_type)
    if headers:
        st.info("Các header hiện tại:")
        st.json(headers)

        header_configs = st.session_state.get("header_configs", {})
        for header_key, header_value in headers.items():
            with st.expander(f"Header: {header_key}", expanded=False):
                col1, col2 = st.columns([3, 3])

                with col1:
                    current_action = header_configs.get(
                        header_key, {}).get("action", "Giữ nguyên")
                    action = st.selectbox(
                        "Hành động",
                        ["Giữ nguyên", "Lấy từ API khác", "Timestamp", "UUID"],
                        index=["Giữ nguyên", "Lấy từ API khác",
                               "Timestamp", "UUID"].index(current_action),
                        key=f"header_action_{selected_tc}_{header_key}"
                    )

                with col2:
                    if action == "Lấy từ API khác":
                        # Giữ nguyên phần này nếu có
                        pass

                if action != "Giữ nguyên":
                    if header_key not in header_configs:
                        header_configs[header_key] = {}
                    header_configs[header_key]["action"] = action

        st.session_state.header_configs = header_configs
    else:
        st.info("Không có header nào trong testcase.")


def render_assertion_ui(row, response_json, expected_status_from_excel, prefix="excel"):
    st.subheader("✅ Chọn các kiểm tra (assertion)")

    session_key = f"assertions_{prefix}"
    status_key = f"selected_status_{prefix}"

    if session_key not in st.session_state:
        st.session_state[session_key] = {}
    if status_key not in st.session_state:
        st.session_state[status_key] = expected_status_from_excel if expected_status_from_excel in [
            200, 201, 400, 401, 403, 404, 500, 502, 503] else 200

    flat = flatten_json(response_json)
    assertions = st.session_state[session_key]

    # Status Code
    st.markdown("### Kiểm tra mã trạng thái HTTP")
    real_status = st.session_state.response_status_code if "response_status_code" in st.session_state else None
    options = [200, 201, 400, 401, 403, 404, 500, 502, 503]
    current_status = st.session_state[status_key]
    index = options.index(current_status) if current_status in options else 0

    selected_status = st.selectbox(
        "Mã trạng thái mong đợi",
        options=options,
        index=index,
        key=status_key
    )

    status_label = f"Status Code = {selected_status} (thực tế: {real_status if real_status else 'N/A'})"
    status_code_checked = st.checkbox(
        status_label, value=True, key=f"chk_status_code_{prefix}")

    if status_code_checked:
        assertions["status_code"] = {
            "type": "equals", "expected": selected_status}

    # Body fields
    st.markdown("### Kiểm tra dữ liệu trong response")
    for key, value in flat.items():
        c1, c2, c3 = st.columns([4, 3, 4])

        with c1:
            checked = st.checkbox(
                key,
                value=assertions.get(key, {}).get("checked", False),
                key=f"chk_{key}_{prefix}"
            )

        if key not in assertions:
            assertions[key] = {}
        assertions[key]["checked"] = checked

        if checked:
            with c2:
                current_type = assertions.get(
                    key, {}).get("type", "bằng giá trị")
                type_index = ["bằng giá trị", "tồn tại", "chứa"].index(
                    current_type) if current_type in ["bằng giá trị", "tồn tại", "chứa"] else 0
                assert_type = st.selectbox(
                    "Loại kiểm tra",
                    ["bằng giá trị", "tồn tại", "chứa"],
                    index=type_index,
                    key=f"type_{key}_{prefix}"
                )

            with c3:
                # Hiển thị giá trị thực tế
                if value is None:
                    original_display = "null"
                elif isinstance(value, (list, dict)):
                    original_display = json.dumps(
                        value, ensure_ascii=False, indent=2)
                else:
                    original_display = str(value)

                st.markdown(f"**Giá trị thực tế:**")
                st.code(original_display, language="json" if isinstance(
                    value, (list, dict)) else None)

                if assert_type == "bằng giá trị":
                    expected = value
                elif assert_type == "chứa":
                    expected = st.text_input(
                        "Chứa chuỗi",
                        value=str(value) if isinstance(value, str) else "",
                        key=f"exp_{key}_{prefix}"
                    )
                else:
                    expected = None

                save_response = st.checkbox(
                    "Lưu giá trị này thành biến collection",
                    value=assertions.get(key, {}).get(
                        "save_to_collection", False),
                    key=f"save_response_{key}_{prefix}"
                )
                if save_response:
                    default_var = f"response_{key.replace('.', '_').replace('[', '').replace(']', '')}"
                    var_name = st.text_input(
                        "Tên biến collection",
                        value=assertions.get(key, {}).get(
                            "var_name", default_var),
                        key=f"var_name_response_{key}_{prefix}"
                    )
                    assertions[key]["save_to_collection"] = True
                    assertions[key]["var_name"] = var_name
                else:
                    assertions[key]["save_to_collection"] = False

            assertions[key].update({
                "type": {"bằng giá trị": "equals", "tồn tại": "exists", "chứa": "contains"}[assert_type],
                "expected": expected if assert_type == "chứa" else value
            })

    st.session_state[session_key] = assertions
