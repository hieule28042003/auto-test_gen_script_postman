# components/ui.py
import streamlit as st
import json
from components.utils import flatten_json, extract_fields, parse_headers


def render_dynamic_config(row, body_raw, body_type, selected_tc, df):
    st.subheader("🔧 Cấu hình giá trị động cho Request Body")
    st.info(
        "Chọn các trường bạn muốn thay đổi giá trị trước khi gửi request (pre-request)")

    if body_raw and body_type.lower() == "json":
        try:
            if isinstance(body_raw, str):
                body_data = json.loads(body_raw)
            else:
                body_data = body_raw

            all_fields = extract_fields(body_data)
            dynamic_configs = st.session_state.get("dynamic_configs", {})

            for field in all_fields:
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
                except:
                    value = None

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

                    with col3:
                        st.markdown("**Giá trị gốc:**")
                        st.code(original_display, language="json" if isinstance(
                            value, (list, dict)) else None)

            st.session_state.dynamic_configs = dynamic_configs

        except Exception as e:
            st.error(f"Lỗi xử lý body: {e}")
    else:
        st.info("Không có body JSON để cấu hình.")


def render_header_config(headers_raw, body_type, selected_tc, df):
    st.subheader("🔧 Cấu hình Header động")
    headers = parse_headers(headers_raw, body_type)
    if headers:
        st.json(headers)
    else:
        st.info("Không có header")


def render_assertion_ui(row, response_json, expected_status_from_excel, prefix="excel"):
    st.subheader("✅ Chọn các kiểm tra (assertion)")

    session_key = f"assertions_{prefix}"
    status_key = f"selected_status_{prefix}"

    if session_key not in st.session_state:
        st.session_state[session_key] = {}

    flat = flatten_json(response_json)
    assertions = st.session_state[session_key]

    real_status = st.session_state.response_status_code if "response_status_code" in st.session_state else "N/A"
    options = [200, 201, 400, 401, 403, 404, 500, 502, 503]
    current_status = st.session_state.get(
        status_key, expected_status_from_excel if expected_status_from_excel in options else 200)

    st.markdown("#### Kiểm tra trong response")

    # === STATUS CODE ===
    col_name, col_check, col_control, col_save = st.columns([3, 0.8, 5, 3])

    with col_name:
        st.markdown("**Status Code**")

    with col_check:
        status_checked = st.checkbox(
            "Check status code",
            value=assertions.get("status_code", {}).get("checked", True),
            key=f"chk_status_code_{prefix}",
            label_visibility="collapsed"
        )

    if "status_code" not in assertions:
        assertions["status_code"] = {}
    assertions["status_code"]["checked"] = status_checked

    if status_checked:
        with col_control:
            selected_status = st.selectbox(
                "Mong đợi mã trạng thái",
                options=options,
                index=options.index(current_status),
                key=status_key,
                label_visibility="collapsed"
            )
            st.caption(f"Thực tế: `{real_status}`")

        with col_save:
            st.write("")

        assertions["status_code"] = {
            "type": "equals", "expected": selected_status}

    st.markdown("<hr style='margin: 15px 0; border-color: #444;'>",
                unsafe_allow_html=True)

    # === CÁC FIELD BODY - GIỐNG HỆT STATUS CODE ===
    for key, value in flat.items():
        col_name, col_check, col_control, col_save = st.columns([3, 0.8, 5, 3])

        with col_name:
            st.markdown(f"**{key}**")

        with col_check:
            checked = st.checkbox(
                "Check field",
                value=assertions.get(key, {}).get("checked", False),
                key=f"chk_{key}_{prefix}",
                label_visibility="collapsed"
            )

        if key not in assertions:
            assertions[key] = {}
        assertions[key]["checked"] = checked
        if checked:
            # Lưu giá trị thực tế để fallback
            assertions[key]["actual_value"] = value
            with col_control:
                current_type = assertions.get(
                    key, {}).get("type", "bằng giá trị")
                type_options = ["bằng giá trị", "tồn tại", "chứa"]
                type_index = type_options.index(
                    current_type) if current_type in type_options else 0
                assert_type = st.selectbox(
                    "Loại kiểm tra cho field này",
                    type_options,
                    index=type_index,
                    key=f"type_{key}_{prefix}",
                    label_visibility="collapsed"
                )

                # Giá trị thực tế (caption xanh)
                if value is None:
                    display_val = "null"
                elif isinstance(value, (list, dict)):
                    display_val = json.dumps(
                        value, ensure_ascii=False, indent=2)
                else:
                    display_val = str(value)

                st.caption(f"Thực tế: `{display_val}`")

                # KHỞI TẠO EXPECTED BAN ĐẦU LÀ VALUE THỰC TẾ
                expected = value

                # Nếu "chứa" → luôn cho nhập giá trị thủ công, ưu tiên giá trị nhập
                if assert_type == "chứa":
                    # Lấy giá trị đã nhập trước đó nếu có (để giữ khi rerun)
                    previous_expected = assertions.get(key, {}).get("expected")
                    default_value = previous_expected if previous_expected is not None and previous_expected != value else str(
                        value) if isinstance(value, str) else ""

                    expected = st.text_input(
                        "Giá trị mong đợi chứa chuỗi",
                        value=default_value,
                        key=f"exp_{key}_{prefix}",
                        label_visibility="collapsed"
                    )
                else:
                    expected = value  # bằng giá trị hoặc tồn tại → dùng value thực tế

            with col_save:
                save_response = st.checkbox(
                    "Lưu biến",
                    value=assertions.get(key, {}).get(
                        "save_to_collection", False),
                    key=f"save_response_{key}_{prefix}"
                )
                if save_response:
                    default_var = f"response_{key.replace('.', '_').replace('[', '').replace(']', '')}"
                    var_name = st.text_input(
                        "Tên biến",
                        value=assertions.get(key, {}).get(
                            "var_name", default_var),
                        key=f"var_name_response_{key}_{prefix}",
                        label_visibility="collapsed"
                    )
                    assertions[key]["save_to_collection"] = True
                    assertions[key]["var_name"] = var_name
                    # KHÔNG override expected – giữ nguyên để assertion dùng
                else:
                    assertions[key]["save_to_collection"] = False

            # Cập nhật expected bình thường (không bị ảnh hưởng bởi lưu biến)
            assertions[key].update({
                "type": {"bằng giá trị": "equals", "tồn tại": "exists", "chứa": "contains"}[assert_type],
                "expected": expected  # Dùng giá trị nhập thủ công hoặc thực tế
            })

        st.markdown("<div style='margin-bottom: 12px;'></div>",
                    unsafe_allow_html=True)

    st.session_state[session_key] = assertions
