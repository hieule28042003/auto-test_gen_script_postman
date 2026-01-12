# components/newman_html_parser.py
import re
import json


def extract_responses_from_htmlextra(html_content: str) -> dict:
    """
    Cải tiến: regex linh hoạt hơn, xử lý key không quote, multiline, và thử parse JSON sau khi fix.
    """
    # Regex tốt hơn: tìm window.newmanRun = { ... }; (không greedy, hỗ trợ multiline)
    pattern = r"window\.newmanRun\s*=\s*(\{[\s\S]*?\});?\s*(?:</script>)?"
    match = re.search(pattern, html_content, re.DOTALL | re.MULTILINE)

    if not match:
        print("Regex không match window.newmanRun!")
        return {}

    raw_js = match.group(1).strip()

    # Fix JS object để parse JSON: thêm quote cho key không có (thường gặp trong htmlextra)
    # Bước 1: Thay key: value → "key": value (chỉ key đơn giản không dấu)
    raw_js_fixed = re.sub(r'([a-zA-Z_]\w*)\s*:\s*', r'"\1": ', raw_js)

    # Bước 2: Thay single quote thành double quote nếu có (đôi khi reporter dùng ')
    raw_js_fixed = raw_js_fixed.replace("'", '"')

    # Bước 3: Xử lý trailing comma (,) trước } hoặc ]
    raw_js_fixed = re.sub(r',\s*([}\]])', r'\1', raw_js_fixed)

    try:
        data = json.loads(raw_js_fixed)
    except json.JSONDecodeError as e:
        # debug
        print(f"JSON parse vẫn lỗi: {e}\nRaw fixed:\n{raw_js_fixed[:500]}...")
        return {}

    result = {}
    logs = data.get("logs", [])  # mảng chính chứa executions
    for log in logs:
        item_name = log.get("name", "").strip()
        response = log.get("response", {})

        if not item_name or not response:
            continue

        status = response.get("code")
        body_str = response.get("body") or response.get(
            "stream", "")  # đôi khi body ở stream

        # Parse body thành dict nếu có thể
        try:
            body_parsed = json.loads(body_str) if body_str.strip() else {}
        except json.JSONDecodeError:
            body_parsed = {"raw_body": body_str} if body_str else {}

        result[item_name] = {
            "status": status,
            "body": body_parsed
        }

    return result
