把可再分发的中日文（CJK）字体放到这个目录（.ttf / .ttc / .otf），例如 Noto Sans CJK。

不要复制微软雅黑、Yu Gothic、Meiryo 等系统字体到这个目录或发布包里。
Windows 会自动尝试使用本机已安装的 Yu Gothic / Meiryo / 微软雅黑。
Linux（阿里云）请安装发行版的 Noto CJK 包，例如：
  sudo apt-get install -y fonts-noto-cjk
或在本目录放入 NotoSansCJK-Bold.ttc，并可用环境变量 AUTO_CUT_FONT_PATH 指定路径。
