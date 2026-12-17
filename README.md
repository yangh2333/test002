# 录音纪要助手

Windows 本地运行的「录音转文字 + 会议纪要」工具。双击启动后在浏览器里操作，音频、转写文本、纪要都保存在本机，只把音频分片发送给你自己配置的识别接口。

## 功能

- **长录音支持**：2 小时甚至更长的录音/视频，自动用 ffmpeg 提取音轨并切成 10 分钟分片，多片并发上传识别
- **断点续跑**：某片失败自动重试，重试时跳过已完成的分片，不用从头再来
- **转写可编辑**：带时间戳浏览，可人工校对后再生成纪要
- **自动纪要**：长文本先分段提炼要点、再汇总，输出「概览 / 核心结论 / 议题与讨论 / 决策与待办 / 风险 / 建议」结构化 Markdown
- **导出**：纪要 Markdown、转写文本 TXT、字幕 SRT
- **接口可换**：语音识别和大模型都走 OpenAI 兼容协议，硅基流动 / OpenAI / Groq / DeepSeek / 通义千问 / Kimi / 智谱 等均可

## 快速开始

### 方式一：使用打包好的 exe

1. 把 `录音纪要助手.exe` 放到任意目录（ffmpeg 已打包进 exe，无需额外安装）
2. 双击运行，浏览器会自动打开界面
3. 进入「设置」，填写语音识别与大模型的 Base URL、API Key，点「测试连接」确认可用
4. 回到「新建转写任务」，拖入文件或选择本机路径，点「开始转写」

### 方式二：从源码运行

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

需要本机有 ffmpeg：把 `ffmpeg.exe` 放在项目根目录，或安装 ffmpeg 并加入 PATH。

## 接口配置

两个接口都需要「OpenAI 兼容」协议，界面上有预设，选好后只需填 API Key。

| 用途 | 推荐服务 | Base URL | 模型示例 |
| --- | --- | --- | --- |
| 语音识别 | 硅基流动 | `https://api.siliconflow.cn/v1` | `FunAudioLLM/SenseVoiceSmall` |
| 语音识别 | OpenAI | `https://api.openai.com/v1` | `whisper-1` |
| 语音识别 | Groq | `https://api.groq.com/openai/v1` | `whisper-large-v3` |
| 纪要生成 | DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` |
| 纪要生成 | 通义千问 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |
| 纪要生成 | Kimi | `https://api.moonshot.cn/v1` | `moonshot-v1-32k` |
| 纪要生成 | Codex / 中转网关 | 网关地址（一般以 `/v1` 结尾） | `gpt-5-codex`（协议选 Responses） |

说明：

- 只填写 Key 不会明文显示，保存在本机配置文件中；界面里「清除」可删除已保存的 Key
- 语音识别必须支持 `POST {Base URL}/audio/transcriptions`（multipart 上传，返回 `text` 或 `segments`）。阿里云智能语音、讯飞等非 OpenAI 兼容协议的服务不能直接使用，需要经过兼容层转发
- 大模型有「接口协议」开关：
  - **Chat Completions**（默认）：请求 `POST {Base URL}/chat/completions`，适用 DeepSeek、通义、Kimi、OpenAI 等
  - **Responses**：请求 `POST {Base URL}/responses`，适用 Codex 网关、只暴露 Responses 的新版模型

## 接入 Codex 网关

1. 「设置 → 大模型」：协议选 **Responses**，Base URL 填 Codex 网关（例如 `https://api.xxx.com/v1`），模型填 `gpt-5-codex` 或网关上实际可用的 ID，填 Key 后「测试连接」
2. 预设里选「Codex 网关（Responses）」会帮你切好协议和模型名，只需补上自己的 Base URL 与 Key
3. 若测试报 404：说明该地址没有 `/responses`，要么换成支持 Responses 的地址，要么把协议改回 Chat Completions（前提是网关支持 `/chat/completions`）
4. 同一套 Key 也可以给 Codex CLI 用，CLI 配置见 `codex-setup/` 目录

## 处理 2 小时录音时会发生什么

1. 读取时长后按「分片时长」（默认 600 秒）切成 12 片左右，转成 16kHz 单声道 mp3，单片刻度通常 3-5MB
2. 按「并发分片数」（默认 3）并行调用识别接口，进度条显示 `转写中 x/12`
3. 结果按分片顺序拼接并校正全局时间戳，生成带时间戳的转写文本
4. 纪要阶段按「分段字数」（默认 6000 字）分段提炼，再合并成最终纪要，避免超出模型上下文
5. 转写完成后自动删除中间音频分片，只保留文本，节省磁盘

遇到服务限流（429）会自动降速重试；也可以把并发调成 1。

## 数据位置

- Windows：`%APPDATA%\HuiJi`
  - `config.json`：接口配置
  - `jobs\<任务ID>\job.json`：转写与纪要结果
  - `logs\app.log`：运行日志
- 其他系统：`~/.huiji`（可用环境变量 `HUIJI_DATA_DIR` 覆盖）

## 打包 Windows exe

在 Windows 上双击 `build_windows.bat`，脚本会创建虚拟环境、安装依赖、自动下载 ffmpeg（失败时可手动把 `ffmpeg.exe` 放到项目根目录），最后用 PyInstaller 生成 `dist\录音纪要助手.exe`。

## 常见问题

- **提示找不到 ffmpeg**：确认 `ffmpeg.exe` 与程序在同一目录
- **401 / 403**：API Key 无效或没有该模型权限，重新填写并点「测试连接」
- **404**：Base URL 写错，应以 `/v1` 结尾（或与服务商文档一致）
- **端口被占用**：程序会在 8765-8795 之间自动挑选可用端口
- **想关闭程序**：设置页底部「退出程序」，或在任务管理器中结束进程
- **转写有错别字**：语音识别的正常现象，可在「转写文本」里人工修改后重新生成纪要
