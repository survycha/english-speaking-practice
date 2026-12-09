# 项目维护指南

英语口语练习是一个 Windows x64 本地工具。浏览器负责录音，Python 在回环地址上提供页面和接口，OpenPronounce 在本机评分。AI 评价由用户主动发起，发送的是结构化评分数据，录音保存在本机。

## 开发原则

- 保持项目轻量，不引入缺乏实际需求的框架、数据库或抽象层。
- 优先修复问题的根本原因，避免叠加临时补丁。
- 新功能应尽量复用现有模块，不重复实现相同逻辑。
- 原始结构化数据是事实来源，不依赖展示文本进行业务逻辑处理。
- 修改功能后清理被替代的代码，并同步更新维护指南。
- 除非有明确需求，不改变现有用户操作体验和数据格式。

## 从哪里改

| 工作 | 文件 |
| --- | --- |
| Windows 启动、安装依赖、环境检查 | `开始练习.cmd`、`配置AI.cmd`、`pronounce_setup.py` |
| 请求校验、页面接口、练习天数 | `pronounce_app.py` |
| WAV 校验、本地评分、报告正文 | `pronounce_scoring.py` |
| 练习记录路径、文件格式、导出 | `pronounce_records.py` |
| AI 模型、凭据、历史开关、评价和出题 | `pronounce_ai.py` |
| 历史筛选、本地音素统计、进步页面 | `pronounce_history.py` |
| 网页与浏览器录音 | `pronounce_ui.html`、`pronounce_recorder.js` |
| 关闭网页后的退出、命令窗口与回收站 | `pronounce_session.py`、`pronounce_console.py`、`pronounce_lock.py`、`pronounce_recycle.py` |

两个 CMD 入口和运行数据以安装目录为基准，与调用时的工作目录无关。保留 `.pronounce-venv`、`config.json`、`ai_settings.json` 和 `口语练习记录` 的现有位置。Python 虚拟环境与安装路径绑定。

## 记录和接口

新记录先写临时目录，再按时间编号发布。修改格式时保留 `metadata.json` 的 `schema_version` 和完整的 OpenPronounce `result.json`。AI 评价保存在 `feedback/<provider>.json` 的 `models` 对象中。更新当前模型的条目时须保留同一服务的其他模型结果。

记录列表只识别按时间编号保存的文件夹。导出使用 `GET /practice/<id>/archive.zip`，目录即时打包。保持 `report.md` 和 `recording.wav` 的查看接口。删除整份记录走 Windows 回收站。复用 `RecordStore` 对时间编号、物理路径和导出文件的检查。AI 请求期间可以查看、导出或删除记录，评价返回后要核对原记录仍然存在且 `metadata.json` 和 `result.json` 未变。

AI 输入以本次完整的 `result.json` 和必要的 `metadata.json` 字段为依据。历史开关是全局配置，默认开启。历史摘要按时间、模式、评分引擎和材料筛选，过去的 AI 评价留在各自的练习记录里。超过输入预算时裁剪历史，若本次结果本身超限则提示用户。历史摘要、音素统计和进步页都从现存记录派生，保存目录里的 HTML 和统计 JSON 可以重建。

服务器只监听 `127.0.0.1`。改变本机状态的请求沿用 Host、Origin 和 `X-Pronounce-Request` 校验。Key 明文保存在本地配置里，网页接口和调试日志避免输出凭据。

## 验证和打包

- 在 Windows 项目根目录运行 `python -B -m unittest discover -s tests`。测试使用临时记录、模拟评分和模拟 AI 请求。
- 检查 `开始练习.cmd --help`、普通启动和 `--no-browser`。帮助不触发依赖安装。自动退出要覆盖刷新、多个标签页和页面未完成初始化的情况。
- 修改记录功能时，用临时目录覆盖朗读和自由模式、WAV 可选、同服务多模型反馈、导出和回收站。可在保存目录里放一份同编号的 ZIP，验证它不影响文件夹记录。请求外部 AI 的测试可使用替身。
- 修改历史时验证单日多次练习、不同模式和引擎版本、低可靠记录、删除后重建，以及关闭历史后只提交本次结构化评估。TTS 用本地英式和美式语音测试播放、停止及缺少语音的提示。
- 改接口或网页行为时，同步更新 `README.md` 和 `英语口语练习工具说明.md`。打包使用程序文件清单，排除 Key、个人配置、录音、报告、锁、虚拟环境和模型缓存。保留 `LICENSE`、`NOTICE.md` 及头像的独立署名和授权记录。
