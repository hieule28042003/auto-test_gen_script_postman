# components/generators.py
import json


def generate_postman_test(assertions, selected_status):
    """
    Sinh Test Script cho Postman (kiểm tra response)
    - Nếu trường được lưu vào collection variable → dùng pm.collectionVariables.get(var_name)
    - Nếu không → dùng giá trị mong đợi gốc
    """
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

        # Kiểm tra nếu trường này được lưu vào collection variable
        var_name = rule.get("var_name")
        use_collection = rule.get("save_to_collection", False)

        if use_collection and var_name:
            expected_js = f'pm.collectionVariables.get("{var_name}")'
            test_name = f"{path} bằng giá trị mong đợi (từ collection variable '{var_name}')"
        else:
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
            test_name = f"{path} bằng giá trị mong đợi"

        if rule["type"] == "equals":
            lines += [
                f'pm.test("{test_name}", function () {{',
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


def generate_pre_request_script(
    row,
    dynamic_configs,
    header_configs=None,
    save_to_collection=False,
    collection_var_name=None
):
    """
    Sinh Pre-request Script cho Postman
    - Hỗ trợ body động (random, timestamp, UUID, lấy từ API khác)
    - Hỗ trợ header động (lấy từ API khác, timestamp, UUID)
    - Lưu giá trị random vào collection variable (ưu tiên) hoặc environment
    - Lưu response vào collection variable nếu save_to_collection=True
    """
    lines = ["// Pre-request Script - Tự động sinh bởi tool"]

    # 1. Xử lý body động
    body_raw = row.get("body")
    if dynamic_configs and body_raw:
        lines.append("// Thay thế giá trị động trong request body")
        lines.append(
            "let body = pm.request.body ? JSON.parse(pm.request.body.raw) : {};")

        for field, cfg in dynamic_configs.items():
            action = cfg["action"]
            js_path = field.replace(".", "']['").replace("[", "'][")
            if not js_path.startswith("["):
                js_path = f"['{js_path}']"

            if action in ["Timestamp", "UUID", "Today", "Random ID", "Random"]:
                var_name = f"random_{field.replace('.', '_').replace('[', '').replace(']', '')}"

                if action == "Timestamp":
                    lines.append(f"body{js_path} = Date.now();")
                elif action == "UUID":
                    lines.append(
                        f"body{js_path} = pm.variables.replaceIn('{{$guid}}');")
                elif action == "Today":
                    lines.append(
                        f"body{js_path} = new Date().toISOString().split('T')[0];")
                elif action == "Random ID":
                    lines.append(
                        f"const {var_name} = Math.random().toString(36).substring(2, 12);")
                    lines.append(f"body{js_path} = {var_name};")
                elif action == "Random":
                    if cfg["random_type"] == "String (custom ký tự)":
                        length = cfg.get("length", 10)
                        lines.append(
                            f"const {var_name} = Array({length}).fill(0).map(() => Math.random().toString(36)[2]).join('');")
                        lines.append(f"body{js_path} = {var_name};")
                    elif cfg["random_type"] == "Number (1-1000)":
                        lines.append(
                            f"const {var_name} = Math.floor(Math.random() * 1000) + 1;")
                        lines.append(f"body{js_path} = {var_name};")
                    elif cfg["random_type"] == "UUID":
                        lines.append(
                            f"const {var_name} = pm.variables.replaceIn('{{$guid}}');")
                        lines.append(f"body{js_path} = {var_name};")
                    elif cfg["random_type"] == "Timestamp":
                        lines.append(f"const {var_name} = Date.now();")
                        lines.append(f"body{js_path} = {var_name};")

                # Lưu random value: ƯU TIÊN collection variable (mặc định True)
                if cfg.get("save_to_collection", True):
                    var_name_custom = cfg.get("var_name", var_name)
                    lines.append(
                        f"pm.collectionVariables.set('{var_name_custom}', {var_name});")
                else:
                    lines.append(
                        f"pm.environment.set('{var_name}', {var_name});")

            elif action == "Lấy từ API khác":
                lines.append(f"// Lấy từ {cfg['prev_tc']} → {cfg['path']}")
                lines.append(
                    f"body{js_path} = pm.environment.get('{cfg['var']}');")

        lines.append(
            "pm.request.body.update({ mode: 'raw', raw: JSON.stringify(body) });")

    # 2. Xử lý header động
    if header_configs:
        lines.append("")
        lines.append("// Thay đổi header động")
        for header_key, cfg in header_configs.items():
            action = cfg["action"]
            if action == "Lấy từ API khác":
                lines.append(
                    f"// Header {header_key} lấy từ {cfg['prev_tc']} → {cfg['path']}")
                lines.append(
                    f"pm.request.headers.upsert({{ key: '{header_key}', value: pm.environment.get('{cfg['var']}') }});")
            elif action == "Timestamp":
                lines.append(
                    f"pm.request.headers.upsert({{ key: '{header_key}', value: Date.now().toString() }});")
            elif action == "UUID":
                lines.append(
                    f"pm.request.headers.upsert({{ key: '{header_key}', value: pm.variables.replaceIn('{{$guid}}') }});")

    # 3. Lưu response vào collection variable (nếu yêu cầu)
    if save_to_collection and collection_var_name:
        lines.append("")
        lines.append(
            "// Lưu response vào collection variable (cho testcase sau)")
        lines.append(
            f"pm.collectionVariables.set('{collection_var_name}', pm.response.json());")

    if len(lines) == 1:
        lines.append("// Không có thay đổi động nào được cấu hình")

    return "\n".join(lines)
