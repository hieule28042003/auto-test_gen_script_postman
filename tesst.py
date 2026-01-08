import subprocess

try:
    result = subprocess.run(["newman", "--version"], capture_output=True, text=True, timeout=10)
    print("Thành công! Newman version:", result.stdout.strip())
except FileNotFoundError:
    print("Vẫn lỗi! PATH chưa update.")
except Exception as e:
    print("Lỗi khác:", e)