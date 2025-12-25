# components/generators.py
import json
import os
from turtle import st
from wsgiref import headers

import requests

from components.utils import flatten_json


def generate_postman_test(assertions, selected_status):
    """
    Sinh Test Script cho Postman (kiểm tra response)
    - Hỗ trợ collection variable nếu có
    - An toàn với rule thiếu "expected"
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

        rule_type = rule.get("type")

        # Nếu dùng collection variable
        if rule.get("save_to_collection", False) and rule.get("var_name"):
            expected_js = f'pm.collectionVariables.get("{rule["var_name"]}")'
            test_name = f"{path} bằng giá trị từ collection variable '{rule['var_name']}'"
        else:
            # An toàn lấy expected, nếu không có thì bỏ qua test này
            expected = rule.get("expected")
            if expected is None:
                # Bỏ qua nếu không có expected (ví dụ chỉ check "tồn tại")
                continue

            if isinstance(expected, str):
                expected_js = f'"{expected}"'
            elif isinstance(expected, (int, float, bool)):
                expected_js = json.dumps(expected)
            else:
                expected_js = json.dumps(expected, ensure_ascii=False)
            test_name = f"{path} bằng giá trị mong đợi"

        if rule_type == "equals":
            lines += [
                f'pm.test("{test_name}", function () {{',
                f'    pm.expect({js_path}).to.eql({expected_js});',
                "});", ""
            ]

        elif rule_type == "exists":
            lines += [
                f'pm.test("{path} tồn tại", function () {{',
                f'    pm.expect({js_path}).to.exist;',
                "});", ""
            ]

        elif rule_type == "contains":
            lines += [
                f'pm.test("{path} chứa giá trị mong đợi", function () {{',
                f'    pm.expect({js_path}).to.include({expected_js});',
                "});", ""
            ]

    if len(lines) == 1:
        lines.append("// Không có assertion nào được cấu hình")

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


# components/generators.py


def generate_advanced_testcases_with_ai(request, response, api_key, model="grok-beta"):
    """Gọi AI (Grok hoặc GPT) để sinh testcase - nhận api_key và model từ app.py"""
    if not api_key:
        return []

    prompt = f"""
Bạn là chuyên gia QA API hàng đầu. Dựa vào request và response sau, sinh tối đa 40 testcase đa dạng nhất có thể (positive, negative, edge, boundary, invalid type, missing field, duplicate, special characters, auth error, rate limit...).

REQUEST:
- Method: {request['method']}
- URL: {request['url']}
- Headers: {json.dumps(request['headers'], indent=2, ensure_ascii=False)}
- Body: {request['body_raw'] if request['body_raw'] else 'None'}

RESPONSE:
- Status: {response['status_code']}
- Body: {json.dumps(response['response_json'], indent=2, ensure_ascii=False)}

Yêu cầu:
- Mỗi testcase có request KHÁC NHAU
- Trả về CHỈ JSON list hợp lệ, không thêm text.

Format:
[
  {{
    "name": "Tên testcase ngắn gọn",
    "description": "Mô tả chi tiết",
    "type": "Positive/Negative/Edge/Security",
    "expected_status": 200,
    "modified_request": {{"body": {{...}}, "headers": {{...}}}} hoặc null,
    "expected_body": {{...}} hoặc null
  }}
]
"""

    try:
        # Chọn URL dựa trên model
        if "grok" in model.lower():
            url = "https://api.x.ai/v1/chat/completions"
        else:
            url = "https://api.openai.com/v1/chat/completions"

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        }
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.8,
            "max_tokens": 4000
        }

        resp = requests.post(url, json=payload, headers=headers, timeout=90)

        if resp.status_code == 200:
            content = resp.json()["choices"][0]["message"]["content"]
            try:
                return json.loads(content)
            except:
                import re
                json_match = re.search(r"\[.*\]", content, re.DOTALL)
                if json_match:
                    return json.loads(json_match.group(0))
                return []
        else:
            print(f"AI Error: {resp.status_code} - {resp.text}")
            return []
    except Exception as e:
        print(f"Exception: {e}")
        return []

# def generate_advanced_testcases_with_ai(request, response):
#     try:
#         import streamlit as st
#     except ImportError:
#         return []  # Nếu không có Streamlit, trả về rỗng

#     api_key = st.secrets.get("OPENAI_API_KEY")
#     if not api_key:
#         st.error("Không tìm thấy OPENAI_API_KEY trong .streamlit/secrets.toml")
#         return []

#     # Prompt chi tiết để sinh nhiều testcase
#     prompt = f"""
# Bạn là chuyên gia QA API. Dựa vào request và response sau, sinh tối đa 30 testcase đa dạng (positive, negative, edge, boundary, invalid type, missing field, duplicate, auth error, v.v.):

# REQUEST:
# Method: {request['method']}
# URL: {request['url']}
# Headers: {json.dumps(request['headers'], indent=2, ensure_ascii=False)}
# Body: {request['body_raw'] if request['body_raw'] else 'None'}

# RESPONSE:
# Status: {response['status_code']}
# Body: {json.dumps(response['response_json'], indent=2, ensure_ascii=False)}

# Yêu cầu:
# - Mỗi testcase có request KHÁC NHAU (thay đổi body/header)
# - Trả về CHỈ JSON list hợp lệ, không thêm text.

# Format:
# [
#   {{"name": "Tên ngắn", "description": "Mô tả", "type": "Positive/Negative/Edge", "expected_status": 200, "modified_request": {{"body": {{...}}, "headers": {{...}}}} hoặc null, "expected_body": {{...}} hoặc null}}
# ]
# """

#     try:
#         headers = {"Authorization": f"Bearer {api_key}",
#                    "Content-Type": "application/json"}
#         payload = {
#             "model": "gpt-4o",
#             "messages": [{"role": "user", "content": prompt}],
#             "temperature": 0.8,
#             "max_tokens": 4000
#         }

#         resp = requests.post("https://api.openai.com/v1/chat/completions",
#                              json=payload, headers=headers, timeout=60)

#         if resp.status_code == 200:
#             content = resp.json()["choices"][0]["message"]["content"]
#             try:
#                 return json.loads(content)
#             except:
#                 import re
#                 json_match = re.search(r"\[.*\]", content, re.DOTALL)
#                 if json_match:
#                     return json.loads(json_match.group(0))
#                 return []
#         else:
#             st.error(f"Lỗi GPT: {resp.status_code} - {resp.text}")
#             return []
#     except Exception as e:
#         st.error(f"Lỗi kết nối GPT: {e}")
#         return []


def generate_postman_test_from_ai_case(testcase, response_json):
    lines = [
        f"// AI Generated Test: {testcase['name']}",
        f"// {testcase['description']}",
        "const res = pm.response.json();",
        "",
        f'pm.test("Status code is {testcase["expected_status"]}", function () {{',
        f'    pm.response.to.have.status({testcase["expected_status"]});',
        "});",
        ""
    ]

    if testcase.get("expected_body"):
        flat_expected = flatten_json(testcase["expected_body"])
        for key, expected_val in flat_expected.items():
            js_path = "res" + \
                "".join([f"?.{p}" if not p.startswith(
                    "[") else p for p in key.split(".")])
            if isinstance(expected_val, str):
                val_str = f'"{expected_val}"'
            else:
                val_str = json.dumps(expected_val, ensure_ascii=False)
            lines += [
                f'pm.test("{key} has correct value", function () {{',
                f'    pm.expect({js_path}).to.eql({val_str});',
                "});"
            ]

    return "\n".join(lines)
