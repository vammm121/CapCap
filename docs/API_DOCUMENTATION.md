# Tài liệu Hướng Dẫn Sử Dụng OmniVoice TTS API (Dành Cho AI Agent & Tool Ngoài)

Tài liệu này được thiết kế theo chuẩn **Machine-Readable & Agent-Ready** để các hệ thống AI (Claude, ChatGPT, LangChain, AutoGPT, n8n, Python Bots, Video Automation Scripts) có thể hiểu và gọi API tạo giọng nói trực tiếp.

---

## 1. Tổng quan dịch vụ (Service Overview)

* **Tên dịch vụ**: OmniVoice Studio REST API
* **Base URL**: `http://127.0.0.1:8080`
* **Interactive Swagger UI**: `http://127.0.0.1:8080/docs`
* **OpenAPI Spec (JSON)**: `http://127.0.0.1:8080/openapi.json`
* **Công nghệ nền tảng**: OmniVoice Multilingual Speech Synthesis (ZeroGPU)
* **Tính năng cốt lõi**:
  1. **Voice Clone**: Sao chép giọng từ file mẫu bất kỳ hoặc dùng theo Hồ sơ giọng (Voice Profile) đã lưu.
  2. **Voice Design**: Tự thiết kế giọng nói bằng mô tả đặc tính (Ngôn ngữ trong 647 thứ tiếng, Giới tính, Độ tuổi, Cao độ, Phong cách).
  3. **ZeroGPU Anti-Quota**: Server tự động phát hiện hết hạn mức ZeroGPU, tự kích hoạt xoay Proxy qua port 29000 và retry trong suốt quá trình xử lý mà caller không cần can thiệp.

---

## 2. Danh sách Endpoints (API Reference)

| Phương thức | Endpoint | Chức năng |
| :--- | :--- | :--- |
| `POST` | `/api/tts/by-profile` | **Khuyên dùng cho AI**: Tạo giọng nhanh từ tên hồ sơ đã lưu |
| `POST` | `/api/tts/clone` | Tạo giọng bằng cách sao chép file âm thanh mẫu hoặc chỉ định profile |
| `POST` | `/api/tts/design` | Tạo giọng bằng các tham số mô tả (ngôn ngữ, giới tính, tuổi, cao độ, phong cách) |
| `GET` | `/api/profiles` | Lấy danh sách toàn bộ hồ sơ giọng mẫu đã cấu hình sẵn trong máy |
| `GET` | `/api/audio/{filename}` | Nghe stream hoặc tải trực tiếp file audio `.wav` đã tạo |
| `POST` | `/api/audio/remove-silence` | **Audio Silence Remover**: Cắt khoảng lặng từ file 1.wav tạo file 2.wav |
| `GET` | `/api/history` | Lấy lịch sử các audio đã được tạo gần đây |
| `GET` | `/api/settings` | Lấy cấu hình hệ thống (Proxy, Rotate URL, Retries, API Port) |
| `POST` | `/api/settings` | Cập nhật và lưu cấu hình hệ thống xuống `outputs/settings.json` |
| `GET` | `/api/proxy/status` | Xem IP proxy hiện tại |
| `POST` | `/api/proxy/rotate` | Yêu cầu đổi sang IP proxy mới ngay lập tức |
| `GET` | `/health` | Kiểm tra trạng thái hoạt động của server |

---

## 3. Chi tiết các Endpoint chính

### 3.1. Tạo giọng nhanh từ Profile đã lưu (Khuyên dùng cho Agent)
Dùng khi bạn muốn AI đọc kịch bản bằng một giọng cụ thể đã được người dùng huấn luyện/cấu hình trong app.

* **Endpoint**: `POST /api/tts/by-profile`
* **Content-Type**: `application/json`

#### Request Body:
```json
{
  "profile": "Giọng mẫu Mặc định (Test Voice)",
  "text": "Xin chào các bạn, chào mừng đã quay trở lại với bản tin công nghệ hôm nay.",
  "speed": 1.0,
  "instruct": "Đọc giọng truyền cảm, rõ ràng"
}
```
* **Chi tiết trường**:
  * `profile` *(string, bắt buộc)*: Tên hoặc ID của hồ sơ giọng mẫu. Server hỗ trợ tìm kiếm mờ (fuzzy match).
  * `text` *(string, bắt buộc)*: Nội dung văn bản cần chuyển thành giọng nói.
  * `speed` *(float, tùy chọn)*: Ghi đè tốc độ đọc (0.5 đến 1.5, mặc định dùng của profile).
  * `instruct` *(string, tùy chọn)*: Ghi đè lời nhắc phong cách.

#### Response:
```json
{
  "status": "success",
  "filename": "api_clone_1730820000.wav",
  "file_path": "C:\\Users\\...\\outputs\\api_clone_1730820000.wav",
  "audio_url": "/api/audio/api_clone_1730820000.wav",
  "file_size_bytes": 352844,
  "meta": {
    "mode": "Voice Clone (API)",
    "lang": "Vietnamese",
    "steps": 32,
    "speed": 1.0,
    "ref": "ref_test.wav"
  }
}
```

---

### 3.2. Sao chép giọng từ file mẫu (Voice Clone)
Dùng khi bạn có sẵn một file `.wav` / `.mp3` mẫu giọng bất kỳ trên ổ đĩa.

* **Endpoint**: `POST /api/tts/clone`
* **Content-Type**: `application/json`

#### Request Body:
```json
{
  "text": "Đoạn văn bản cần chuyển thành giọng nói.",
  "ref_audio_path": "C:\\Users\\vanminh121\\Documents\\New folder (5)\\ref_test.wav",
  "language": "Vietnamese",
  "instruct": "Đọc giọng tự nhiên, vui vẻ, hào hứng",
  "ref_text": "Câu nói trong file mẫu nếu biết (để trống nếu không rõ)",
  "steps": 32,
  "guidance_scale": 2.0,
  "speed": 1.0,
  "denoise": true,
  "post_process": true,
  "post_optim": true
}
```

---

### 3.3. Thiết kế giọng nói qua mô tả (Voice Design)
Dùng khi không có file audio mẫu mà muốn tạo giọng mới hoàn toàn dựa trên đặc tính nhân vật.

* **Endpoint**: `POST /api/tts/design`
* **Content-Type**: `application/json`

#### Request Body:
```json
{
  "text": "Kính chào quý khách! Cảm ơn quý khách đã gọi đến tổng đài.",
  "language": "Vietnamese",
  "gender": "Female / 女",
  "age": "Young Adult / 青年",
  "pitch": "Moderate Pitch / 中音调",
  "style": "Auto",
  "steps": 32,
  "guidance_scale": 2.0,
  "speed": 1.0
}
```

* **Các giá trị hợp lệ cho các trường mô tả**:
  * `gender`: `"Auto"`, `"Male / 男"`, `"Female / 女"`
  * `age`: `"Auto"`, `"Young Adult / 青年"`, `"Middle-aged / 中年"`
  * `pitch`: `"Auto"`, `"Low Pitch / 低音调"`, `"Moderate Pitch / 中音调"`, `"Very High Pitch / 极高音调"`
  * `style`: `"Auto"`, `"Whisper / 耳语"`

---

### 3.4. Lấy danh sách hồ sơ giọng có sẵn (List Profiles)
* **Endpoint**: `GET /api/profiles`
* **Response**:
```json
{
  "count": 1,
  "profiles": [
    {
      "id": "prof_1793888106547",
      "name": "Giọng mẫu Mặc định (Test Voice)",
      "ref_path": "C:\\Users\\...\\ref_test.wav",
      "lang": "Vietnamese",
      "instruct": "Đọc giọng tự nhiên, rõ ràng, truyền cảm.",
      "steps": 32,
      "gs": 2.0,
      "speed": 1.0
    }
  ]
}
```

---

### 3.5. Audio Silence Remover (Cắt khoảng lặng âm thanh)
Công cụ phân tích năng lượng và loại bỏ khoảng lặng dư thừa giữa các câu, tạo ra cặp file chuẩn: **1.wav (gốc)** và **2.wav (đã loại bỏ khoảng lặng)**.

* **Endpoint**: `POST /api/audio/remove-silence`
* **Content-Type**: `application/json`

#### Request Body:
```json
{
  "input_path": "1.wav",
  "output_path": "2.wav",
  "threshold_mode": "adaptive",
  "min_silence_ms": 250,
  "keep_silence_ms": 80
}
```

#### Response:
```json
{
  "status": "success",
  "file_1_original": "1.wav",
  "file_2_silence_removed": "2.wav",
  "audio_url": "/api/audio/2.wav",
  "original_audio_url": "/api/audio/1.wav",
  "stats": {
    "orig_duration": 10.4,
    "new_duration": 7.2,
    "silence_cut_sec": 3.2,
    "saved_percent": 30.8,
    "threshold_used_db": -38.5
  }
}
```

> **Lưu ý**: Tất cả các API tạo giọng (`/api/tts/clone`, `/api/tts/design`, `/api/tts/by-profile`) đều mặc định bật `"remove_silence": true` và trả về đồng thời cả 2 file `1.wav` và `2.wav` cùng thống kê thời lượng cắt giảm!

---

## 4. Cấu hình Tool / Function Calling cho AI Agent (OpenAI & Anthropic Format)

### 4.1. OpenAI Function Calling Schema
Dán trực tiếp schema này vào trường `tools` của OpenAI Chat Completion hoặc LangChain:

```json
[
  {
    "type": "function",
    "function": {
      "name": "omnivoice_generate_by_profile",
      "description": "Chuyển đổi văn bản thành giọng nói bằng hồ sơ giọng mẫu (Voice Profile) đã lưu trong OmniVoice Studio.",
      "parameters": {
        "type": "object",
        "properties": {
          "profile": {
            "type": "string",
            "description": "Tên hoặc ID của hồ sơ giọng mẫu (ví dụ: 'Giọng mẫu Mặc định (Test Voice)')"
          },
          "text": {
            "type": "string",
            "description": "Văn bản cần đọc thành file audio"
          },
          "speed": {
            "type": "number",
            "description": "Tốc độ đọc, mặc định 1.0 (phạm vi 0.5 đến 1.5)"
          },
          "instruct": {
            "type": "string",
            "description": "Chỉ dẫn phong cách đọc (ví dụ: 'Đọc vui vẻ, sôi nổi')"
          }
        },
        "required": ["profile", "text"]
      }
    }
  },
  {
    "type": "function",
    "function": {
      "name": "omnivoice_voice_design",
      "description": "Tạo giọng nói mới bằng các thông số đặc tính như giới tính, độ tuổi, cao độ, phong cách.",
      "parameters": {
        "type": "object",
        "properties": {
          "text": {
            "type": "string",
            "description": "Văn bản cần đọc thành file audio"
          },
          "language": {
            "type": "string",
            "description": "Ngôn ngữ đọc, mặc định 'Vietnamese' hoặc 'English'"
          },
          "gender": {
            "type": "string",
            "enum": ["Auto", "Male / 男", "Female / 女"],
            "description": "Giới tính của giọng đọc"
          },
          "age": {
            "type": "string",
            "enum": ["Auto", "Young Adult / 青年", "Middle-aged / 中年"],
            "description": "Độ tuổi của người đọc"
          },
          "pitch": {
            "type": "string",
            "enum": ["Auto", "Low Pitch / 低音调", "Moderate Pitch / 中音调", "Very High Pitch / 极高音调"],
            "description": "Cao độ của giọng"
          },
          "speed": {
            "type": "number",
            "description": "Tốc độ đọc (0.5 đến 1.5)"
          }
        },
        "required": ["text"]
      }
    }
  }
]
```

---

## 5. Mã mẫu tích hợp (Code Examples)

### 5.1. Python (Requests)
```python
import requests

BASE_URL = "http://127.0.0.1:8080"

# 1. Lấy danh sách profiles
profiles = requests.get(f"{BASE_URL}/api/profiles").json()
print("Danh sách hồ sơ có sẵn:", [p["name"] for p in profiles.get("profiles", [])])

# 2. Tạo giọng nói từ profile
payload = {
    "profile": "Giọng mẫu Mặc định (Test Voice)",
    "text": "Chào bạn! Đây là đoạn âm thanh được sinh tự động từ script Python thông qua Local API.",
    "speed": 1.0,
    "instruct": "Đọc tự nhiên và truyền cảm"
}
response = requests.post(f"{BASE_URL}/api/tts/by-profile", json=payload)
res_data = response.json()

print("File đã lưu tại:", res_data["file_path"])
print("URL nghe tải trực tiếp:", f"{BASE_URL}{res_data['audio_url']}")
```

### 5.2. cURL
```bash
# Tạo giọng bằng Profile
curl -X POST "http://127.0.0.1:8080/api/tts/by-profile" \
     -H "Content-Type: application/json" \
     -d '{
       "profile": "Giọng mẫu Mặc định (Test Voice)",
       "text": "Xin chào! Đây là audio được tạo bằng lệnh cURL.",
       "speed": 1.0
     }'

# Tải file âm thanh vừa sinh
curl -O "http://127.0.0.1:8080/api/audio/api_clone_1730820000.wav"
```

### 5.3. Node.js (Fetch)
```javascript
const baseUrl = 'http://127.0.0.1:8080';

async function createVoice() {
  const res = await fetch(`${baseUrl}/api/tts/by-profile`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      profile: 'Giọng mẫu Mặc định (Test Voice)',
      text: 'Đây là giọng đọc được tạo từ ứng dụng Node.js!',
      speed: 1.0
    })
  });
  const data = await res.json();
  console.log('Audio file created at:', data.file_path);
}

createVoice();
```

---

## 6. Chỉ dẫn System Prompt cho AI Agent

Nếu bạn muốn cấu hình cho một AI Agent (như ChatGPT, Claude, AutoGPT) biết cách tự động sử dụng tool này, hãy thêm đoạn sau vào System Prompt:

```markdown
### OmniVoice TTS Tool Capabilities:
- You have access to a local Text-to-Speech API running at http://127.0.0.1:8080.
- When the user asks you to produce spoken audio or voiceover for a script:
  1. Call `GET http://127.0.0.1:8080/api/profiles` to check available cloned voices.
  2. Call `POST http://127.0.0.1:8080/api/tts/by-profile` with the selected profile name and the text script.
  3. Return the absolute file path and audio URL so the user can import it directly into CapCut, Premiere Pro, or play it.
- If no voice profile matches or the user wants a new persona, use `POST http://127.0.0.1:8080/api/tts/design` specifying gender, age, pitch, and style.
```
