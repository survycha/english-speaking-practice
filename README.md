# 英语口语练习

这是一个 Windows 口语练习工具。用浏览器录音，OpenPronounce 会在本机评分，并在报告中标出值得复听的词。想接着练，可以请 AI 看报告，给一句新的跟读句或出一道口语题。

## 第一次练习

从 [GitHub Releases](https://github.com/survycha/english-speaking-practice/releases) 下载 Windows ZIP。

1. 安装 64 位 Python 3.10 至 3.13。把程序包解压到可写的文件夹，双击 `开始练习.cmd`。首次启动会联网安装依赖。看到 AI 配置提示时，可以输入 `N` 跳过。
2. 浏览器打开后，允许页面使用麦克风。想照着原文读，就选「朗读模式」并填入英文原文。想自己说一段，就选「自由模式」，也可以先填一道口语题。
3. 录完先回听，确认录音清楚后点「生成评估」。如果本机还没有评估所需的语音模型，这一步会联网下载。评估完成后，在右栏点「查看」读报告，或点「打开文件目录」找到 ZIP。

每次评估生成一份 ZIP，保存在 `口语练习记录` 文件夹。ZIP 里的 `report.md` 可以直接阅读，也可以上传到聊天里请人帮忙看。`result.json` 保存原始评分数据。需要保留声音时，在评估前勾选保存 WAV，ZIP 里就会多一份 `recording.wav`。

## 请 AI 评价

双击 `配置AI.cmd` 添加 API Key。同一家 AI 可以保存多把 Key。要换一把已保存的 Key 或移除旧 Key，进入「切换 API」或「删除 API」，先选品牌，再选编号。这两个菜单会显示完整 Key。

生成发音评估后，在网页选模型，再点「生成AI评价」。工具会将本次报告和相关评分数据发送给所选服务，录音留在本机。AI 的评价和下一项练习会写回本次 ZIP。AI 出口语题时，页面会切换到「自由模式」并填入题目。AI 给跟读句时，页面会切换到「朗读模式」并填入原文。

`ai_settings.json` 存有明文 Key。准备分享程序时，将这个文件、`config.json`、练习记录和虚拟环境留在自己的电脑上。

## 许可和来源

本工具的源代码和说明文档采用 AGPL-3.0-or-later，完整条款见 [LICENSE](LICENSE)。发音评分使用 OpenPronounce 1.1.0。依赖、模型和数据来源见 [第三方声明](NOTICE.md)。 [OpenPronounce 许可说明](https://openpronounce.github.io/docs/licensing.html)

公开版附八款第三方头像。DeepSeek 头像按 CC BY-NC-SA 4.0 单独授权。其余七款随软件再分发的授权范围尚未核实。作者、来源和改图说明见 [头像素材说明](avatars/NOTICE.md)。

录音格式、评估字段和本地 HTTP 接口见 [完整使用说明](英语口语练习工具说明.md)。
