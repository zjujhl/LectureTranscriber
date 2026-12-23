# 课堂视频转文字

把课堂视频里的讲话转成 Word 文字稿和字幕。识别全程在自己的电脑上完成，不上传视频。

- 视频拖进窗口就能转，可以一次放多个
- 文字稿按段落排好，带视频时间；拿不准的地方会标黄
- 可以按课程设置术语，减少专业词写错；数学类课程会把“西塔”“派”写成 θ、π
- 中途停止也没关系，下次接着转

## 安装

**[下载安装包](https://github.com/zjujhl/LectureTranscriber/releases/latest/download/LectureTranscriber-Setup.exe)**（约 20 MB），双击运行，选好位置后点“开始安装”。

安装时会自动联网下载约 9.6 GB（语音模型和运行环境），时间看网速，可能要一个小时或更久。中途断网或关掉都没关系，再打开安装包会接着装。

电脑需要：

| | 要求 |
|---|---|
| 系统 | 64 位 Windows 10（1809 以上）或 Windows 11 |
| 显卡 | NVIDIA 显卡，GTX 16 系列或更新；显存至少 6 GB，建议 8 GB |
| 硬盘 | 安装时至少 16 GB 空闲，装好后约占 11 GB |

安装包没有花钱买数字签名，Windows 可能会提示“已保护你的电脑”。确认是从这个页面下载的，就点“更多信息 → 仍要运行”。

不想用了，在 Windows 的“设置 → 应用”里卸载。转好的文字稿在视频旁边，不会删除。

## 使用

双击桌面上的“课堂视频转文字”，把视频拖进去，选好课程，点“开始转写”。结果保存在视频旁边。

也可以在终端里用命令，`transcribe -h` 查看说明：

```
transcribe 第1节.mp4 第2节.mp4 -c 微积分
```

识别结果没有经过人工校对，重要内容请对照视频核对。

## 自己打包

`app` 是程序，`_setup/installer` 是安装包的源码。打包只需要 Windows 和一份已经装好的程序，不用装别的工具：

```
powershell -ExecutionPolicy Bypass -File _setup\installer\build.ps1 -Program D:\LectureTranscriber
```

生成的文件在 `_setup\installer\dist`。

## 用到的项目

语音识别和时间对齐用的是 [Qwen3-ASR](https://huggingface.co/Qwen/Qwen3-ASR-1.7B) 和 [Qwen3-ForcedAligner](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B)（Apache 2.0），另外用到了 PyTorch、Silero VAD、PyAV、python-docx、pywebview 等开源项目。

## 许可证

本项目的代码采用 [MIT 许可证](LICENSE)，可自由使用、修改和分发，但需保留版权声明。上面列出的模型和开源项目各自遵循自己的许可证。
