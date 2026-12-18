# Storybook Animation · 绘本动画

把一张多格原画或一组独立姿态合成绘本短片。这个 Codex Skill 包含中文分镜与美术指南、离线渲染脚本和自动化测试。可以单独用 Python 运行。渲染过程不需要 API Key。

**从表演开始。** 角色先睁眼、再眯眼、最后偷看，可以在相邻姿态间短淡化。换装或突然揭晓时直接切换，两套衣服就不会叠在一起。背景画得太满时，让远景退进淡色的水痕，把密集的刺绣留给爱炫耀的人。

## 安装为 Codex Skill

把 [skills/storybook-animation](skills/storybook-animation) 整个目录复制到 Codex 的 skills 目录中，保持 `storybook-animation/SKILL.md` 这一层级。使用默认位置时通常是 `~/.codex/skills/storybook-animation`。已存在同名目录时先备份。重新打开会话后可以这样调用。

> 用 $storybook-animation 给这个故事设计分镜。先用四个连续姿势试做孩子开口、父亲愣住的反应。画面保留纸白、冷暖对比和夸张表情。先检查换姿，再合成 GIF、带旁白的 MP4 和分镜画布。只用本地素材。

## 自己跑一个镜头

需要 Python 3.12+ 和 Pillow。建议在独立虚拟环境中使用已审核的依赖。视频模式另需支持 libx264 的 FFmpeg。只做 GIF 时无需视频编码器。

在仓库根目录放一张 2 列 2 行、每格 16∶9 的不透明原画 `poses.png`，将下面的内容保存为 `film.json`。

```json
{
  "fps": 25,
  "size": [1280, 720],
  "shots": [
    {
      "sheet": "poses.png",
      "grid": [2, 2],
      "ticks": [12, 8, 10, 20],
      "fade": [2, 2, 0, 0]
    }
  ]
}
```

```sh
python -I -X utf8 skills/storybook-animation/scripts/render.py film.json preview --gif-only --zip
python -I -X utf8 skills/storybook-animation/scripts/render.py film.json final --canvas
```

这个例子长 2 秒，包含 50 帧。检查 `preview/S001.gif` 和原帧，再看 `final/film.mp4`。若有录好的混音，在 JSON 顶层加入 `"audio": "mix.wav"`。输出目录须为新目录。

| 文件 | 用途 |
| --- | --- |
| [SKILL.md](skills/storybook-animation/SKILL.md) | 从试镜走到完整交付 |
| [导演与美术](skills/storybook-animation/references/direction.md) | 留白、虚实、道具交接、步态与成本判断 |
| [原画设计](skills/storybook-animation/references/poses.md) | 设计动作和多格图版，检查连续性 |
| [时间表与命令](skills/storybook-animation/references/render.md) | 精确帧时、WAV、Ezgif 与画布 ZIP |
| [安全边界](SECURITY.md) | 输入限制、风险与复核方法 |

## 开发检查

运行 `python -I tests/test_render.py -v`。测试在临时目录生成几何色块与短音轨，无需准备故事素材。未找到 FFmpeg 时会跳过带音轨的视频测试。

脚本负责处理已完成的姿态和混音。人物绘制、配音录制、复杂分层、口型、烧录字幕和在线生成需另行完成。仓库不包含私人影片、角色原画、配音、密钥或第三方软件。
