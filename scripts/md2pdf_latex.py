#!/usr/bin/env python3
"""
Markdown 到 PDF 转换器 (使用 pandoc + LaTeX)
使用 XeLaTeX 作为排版引擎，提供专业的排版质量和完善的中文支持
限制为单核运行，避免占用过多CPU资源
"""

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

# 限制使用单核CPU
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"
os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
os.environ["NUMEXPR_NUM_THREADS"] = "1"

# 设置进程优先级为低优先级（nice值）
try:
    os.nice(10)  # 提高nice值，降低优先级
except (OSError, PermissionError):
    pass  # 如果没有权限就跳过


# LaTeX 模板头部 - 优化中文排版
LATEX_HEADER = r"""
\usepackage{fontspec}
\usepackage{xeCJK}

% 版面（更接近杂志的留白与行长）
\usepackage{geometry}
\geometry{
  a4paper,
  left=2.4cm,
  right=2.4cm,
  top=2.8cm,
  bottom=3.0cm,
  headheight=26pt,
  headsep=0.8cm,
  footskip=1.2cm
}

% 更合理的中文断行（避免挤压）
\XeTeXlinebreaklocale "zh"
\XeTeXlinebreakskip = 0pt plus 1pt

% 中文字体（优先 Noto，其次 Source Han）
\IfFontExistsTF{Noto Serif CJK SC}{
  \setCJKmainfont{Noto Serif CJK SC}[
    BoldFont=Noto Serif CJK SC Bold
  ]
}{
  \setCJKmainfont{Source Han Serif SC}
}
\IfFontExistsTF{Noto Sans CJK SC}{\setCJKsansfont{Noto Sans CJK SC}}{}
\IfFontExistsTF{Noto Sans Mono CJK SC}{\setCJKmonofont{Noto Sans Mono CJK SC}}{}

% 英文字体 - 更具“杂志感”的 Pagella（正文）+ Heros（标题/无衬线）
\setmainfont{TeX Gyre Pagella}[
  Ligatures=TeX
]
\setsansfont{TeX Gyre Heros}
\setmonofont{Liberation Mono}

% 常用符号（避免主字体缺字，例如 ✓ / ✗）
\usepackage{newunicodechar}
\IfFontExistsTF{Noto Sans Symbols2}{
  \newfontfamily\symbolfont{Noto Sans Symbols2}
}{
  \newfontfamily\symbolfont{Noto Sans Symbols}
}
\newunicodechar{✓}{{\symbolfont ✓}}
\newunicodechar{✗}{{\symbolfont ✗}}

% 微排版与基础段落
\usepackage{microtype}
\usepackage{setspace}
\setstretch{1.25}
\setlength{\parindent}{0pt}
\setlength{\parskip}{0.7em}
\setlength{\emergencystretch}{2em}
\clubpenalty=10000
\widowpenalty=10000
\displaywidowpenalty=10000

% 颜色体系（偏克制的杂志风）
\usepackage{xcolor}
\definecolor{textcolor}{RGB}{33, 37, 41}
\definecolor{titlecolor}{RGB}{11, 37, 69}
\definecolor{linkcolor}{RGB}{0, 102, 204}
\definecolor{codebackground}{RGB}{246, 248, 250}
\definecolor{codeborder}{RGB}{208, 215, 222}
\definecolor{quotebackground}{RGB}{248, 249, 250}
\definecolor{quoteborder}{RGB}{11, 37, 69}
\definecolor{inlinecodebg}{RGB}{242, 244, 246}
\definecolor{tablehead}{RGB}{236, 239, 243}

% 全局文本颜色（别让正文“死黑”）
\AtBeginDocument{\color{textcolor}}

% 图片/表格
\usepackage{graphicx}
\usepackage{booktabs}
\usepackage{array}
\usepackage{colortbl}
\arrayrulecolor{gray!35}
\renewcommand{\arraystretch}{1.25}

% 页眉页脚（更像杂志的 running header）
\usepackage{fancyhdr}
\pagestyle{fancy}
\fancyhf{}
\renewcommand{\sectionmark}[1]{\markboth{#1}{}}
\fancyhead[L]{\fontsize{10}{12}\selectfont\sffamily\color{gray!70}\nouppercase{\leftmark}}
\fancyhead[R]{\fontsize{10}{12}\selectfont\sffamily\color{gray!70}\thepage}
\renewcommand{\headrulewidth}{0.4pt}
\renewcommand{\headrule}{\hbox to\headwidth{\color{gray!20}\leaders\hrule height \headrulewidth\hfill}}
\renewcommand{\footrulewidth}{0pt}

% 标题/作者/日期（更像杂志封面）
\usepackage{titling}
\setlength{\droptitle}{-1.2cm}
\pretitle{\begin{flushleft}\sffamily\bfseries\addfontfeature{LetterSpace=2.0}\fontsize{32}{40}\selectfont\color{titlecolor}}
\posttitle{\par\vspace{0.5em}{\color{titlecolor!30}\rule{0.35\linewidth}{1pt}}\par\vspace{1.2em}\end{flushleft}}
\preauthor{\begin{flushleft}\sffamily\fontsize{12}{14}\selectfont\color{gray!70}}
\postauthor{\par\end{flushleft}}
\predate{\begin{flushleft}\sffamily\fontsize{12}{14}\selectfont\color{gray!70}}
\postdate{\par\vspace{2.0em}\end{flushleft}}

% 标题样式（章节更有层级感）
\usepackage{titlesec}
\newcommand{\HeadingFont}{\sffamily\bfseries\addfontfeature{LetterSpace=1.5}}
\titleformat{\section}
  {\HeadingFont\fontsize{22}{28}\selectfont\color{titlecolor}}
  {\ifnum\value{secnumdepth}>0\relax\thesection\hspace{0.8em}\fi}{0pt}{}
  [\vspace{0.35em}{\color{titlecolor!30}\rule{\textwidth}{0.6pt}}]
\titleformat{\subsection}
  {\HeadingFont\fontsize{16}{22}\selectfont\color{titlecolor}}
  {\ifnum\value{secnumdepth}>0\relax\thesubsection\hspace{0.8em}\fi}{0pt}{}
\titleformat{\subsubsection}
  {\HeadingFont\fontsize{13}{18}\selectfont\color{titlecolor}}
  {\ifnum\value{secnumdepth}>0\relax\thesubsubsection\hspace{0.8em}\fi}{0pt}{}

\titlespacing*{\section}{0pt}{1.6em}{0.7em}
\titlespacing*{\subsection}{0pt}{1.1em}{0.4em}
\titlespacing*{\subsubsection}{0pt}{0.9em}{0.3em}

% 列表样式（更紧凑但不拥挤）
\usepackage{enumitem}
\setlist[itemize]{
  itemsep=0.25em,
  parsep=0em,
  topsep=0.4em,
  leftmargin=1.6em
}
\setlist[enumerate]{
  itemsep=0.25em,
  parsep=0em,
  topsep=0.4em,
  leftmargin=1.8em
}

% 代码块 - 用 mdframed 重置 pandoc 的 Shaded 环境（兼容 verbatim）
\usepackage{fvextra}
\DefineVerbatimEnvironment{Highlighting}{Verbatim}{
  commandchars=\\\{\},
  breaklines=true,
  breakanywhere=true,
  fontsize=\fontsize{11.5}{15}\selectfont
}
\usepackage{mdframed}
\makeatletter
\@ifundefined{Shaded}{\newenvironment{Shaded}{}{}}{}
\makeatother
\renewenvironment{Shaded}{%
  \begin{mdframed}[
    backgroundcolor=codebackground,
    linecolor=codeborder,
    linewidth=0.8pt,
    roundcorner=6pt,
    innertopmargin=10pt,
    innerbottommargin=10pt,
    innerleftmargin=12pt,
    innerrightmargin=12pt,
    skipabove=10pt,
    skipbelow=10pt
  ]
}{%
  \end{mdframed}
}

% 内联代码样式（零宽空格已在预处理中插入，此处仅设置字体）
\let\oldtexttt\texttt
\renewcommand{\texttt}[1]{%
  \ifmmode
    \oldtexttt{#1}%
  \else
    {\ttfamily\small\color{textcolor}#1}%
  \fi
}

% 图片标题样式
\usepackage{caption}
\captionsetup{
  font={small},
  labelfont={bf,color=titlecolor},
  textfont={color=textcolor},
  skip=8pt
}

% 引用块样式 - 更像杂志的“侧栏/引文”
\renewenvironment{quote}{%
  \begin{mdframed}[
    backgroundcolor=quotebackground,
    linecolor=quoteborder!60,
    linewidth=4pt,
    topline=false,
    rightline=false,
    bottomline=false,
    innerleftmargin=15pt,
    innerrightmargin=10pt,
    innertopmargin=10pt,
    innerbottommargin=10pt,
    skipabove=10pt,
    skipbelow=10pt
  ]
  \rmfamily\itshape\fontsize{13}{20}\selectfont\color{titlecolor!85!black}
}{%
  \end{mdframed}
}

% 脚注样式
\usepackage[hang,flushmargin]{footmisc}
\renewcommand{\footnotelayout}{\fontsize{12}{15}\selectfont}
\renewcommand{\footnotemargin}{1em}

% 脚注上标略微放大
\makeatletter
\renewcommand{\@makefnmark}{\hbox{\textsuperscript{\fontsize{11}{13}\selectfont\@thefnmark}}}
\makeatother

% URL 换行更友好
\usepackage{xurl}

% hyperref 包必须在最后加载
\usepackage{hyperref}
\hypersetup{
  colorlinks=true,
  linkcolor=linkcolor,
  urlcolor=linkcolor,
  citecolor=linkcolor,
  filecolor=linkcolor,
  bookmarksnumbered=true,
  pdfstartview=FitH,
  unicode=true,
  breaklinks=true
}

% Pandoc 水平分割线样式（通过 Lua filter 调用）
% 注意：不要重定义 \\rule（它在 LaTeX/各类宏包里被广泛使用，且带可选参数），否则容易触发编译错误。
\newcommand{\mdHorizontalRule}{%
  \par\vspace{1.0em}%
  \begin{center}{\color{gray!40}\rule{0.5\linewidth}{0.6pt}}\end{center}%
  \vspace{1.0em}\par
}
"""


def check_dependencies():
    """检查必要的依赖是否安装"""
    missing = []

    # 检查 pandoc
    try:
        subprocess.run(["pandoc", "--version"], capture_output=True, check=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        missing.append("pandoc")

    # 检查 xelatex
    try:
        subprocess.run(["xelatex", "--version"], capture_output=True, check=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        missing.append("xelatex (texlive-xetex)")

    if missing:
        print(f"错误：缺少必要的依赖: {', '.join(missing)}")
        print("\n安装方法：")
        if "pandoc" in missing:
            print("  pandoc: sudo apt install pandoc")
        if "xelatex (texlive-xetex)" in missing:
            print("  xelatex: sudo apt install texlive-xetex texlive-fonts-recommended texlive-latex-extra")
        sys.exit(1)


def preprocess_markdown(content):
    """
    预处理 Markdown 内容，修复常见的格式问题
    """
    lines = content.split("\n")
    processed_lines = []
    in_code_block = False
    in_yaml_frontmatter = False

    for i, line in enumerate(lines):
        # 检测 YAML front-matter（只在文档开头）
        if i == 0 and line.strip() == "---":
            in_yaml_frontmatter = True
            processed_lines.append(line)
            continue

        # YAML front-matter 结束
        if in_yaml_frontmatter and line.strip() == "---":
            in_yaml_frontmatter = False
            processed_lines.append(line)
            continue

        # 在 YAML front-matter 中，直接保留
        if in_yaml_frontmatter:
            processed_lines.append(line)
            continue

        # 检测代码块边界
        if line.strip().startswith("```"):
            in_code_block = not in_code_block
            processed_lines.append(line)
            continue

        # 处理引号和其他格式
        if not in_code_block:
            # 智能转换中文引号：将成对的 " 转换为 " 和 "
            # 使用状态机跟踪引号开闭
            processed_line = ""
            quote_open = False
            for char in line:
                if char == '"':
                    if quote_open:
                        processed_line += "\u201d"  # 闭引号 "
                        quote_open = False
                    else:
                        processed_line += "\u201c"  # 开引号 "
                        quote_open = True
                else:
                    processed_line += char
            line = processed_line

            # 在 inline code 中插入零宽空格，使其可在 /._-::= 等处断行
            def _insert_zwsp(m):
                code = m.group(1)
                # 在常见分隔符后插入零宽空格 U+200B
                result = re.sub(r'([/._\-:=])', lambda sep: sep.group(1) + "\u200b", code)
                return f'`{result}`'
            line = re.sub(r'`([^`]+)`', _insert_zwsp, line)

            # 后备方案：如果 Markdown 中仍使用 `` 和 ''，转换为 Unicode 引号
            line = line.replace("``", "\u201c").replace("''", "\u201d")

            # 将文档中间的 --- 转换为 Unicode 破折号，避免被误判为 YAML 或表格
            # 只处理独立成行的 ---（前后可能有空格）
            if re.match(r"^\s*---\s*$", line):
                # 使用 Unicode em dash (—) 的三连形式
                line = "———"

            # Pandoc 对“（https://...）”这种写法不一定会自动识别为超链接；
            # 这里将其转换为 autolink 形式“（<https://...>）”，保证 PDF 中可点击。
            line = re.sub(r"（(https?://[^）<>\\s]+)）", r"（<\\1>）", line)

        processed_lines.append(line)

        # 如果当前行是非空文本，且下一行是列表项，则在它们之间插入空行
        # 这样可以避免文本和列表被排在同一行
        if i < len(lines) - 1 and not in_code_block and not in_yaml_frontmatter:
            next_line = lines[i + 1]
            # 检查下一行是否是列表项
            is_next_list = re.match(r"^\s*[-*+]\s", next_line) or re.match(r"^\s*\d+\.\s", next_line)
            if is_next_list:
                # 检查当前行是否是非空文本（不是标题、不是列表项、不是空行）
                is_current_text = (
                    line.strip()  # 非空
                    and not re.match(r"^\s*#+\s", line)  # 不是标题
                    and not re.match(r"^\s*[-*+]\s", line)  # 不是无序列表
                    and not re.match(r"^\s*\d+\.\s", line)  # 不是有序列表
                    and not line.strip().startswith(">")  # 不是引用块
                    and not line.strip().startswith("|")  # 不是表格
                )
                if is_current_text:
                    # 插入空行
                    processed_lines.append("")

    return "\n".join(processed_lines)


def md_to_pdf(md_file, pdf_file=None, custom_header=None):
    """
    将 Markdown 文件转换为 PDF (使用 pandoc + XeLaTeX)

    Args:
        md_file: Markdown 文件路径
        pdf_file: 输出 PDF 文件路径（可选，默认为同名.pdf）
        custom_header: 自定义 LaTeX 头部（可选）
    """
    check_dependencies()

    invocation_cwd = Path.cwd()

    md_path = Path(md_file).expanduser()
    if not md_path.is_absolute():
        md_path = (invocation_cwd / md_path).resolve()
    else:
        md_path = md_path.resolve()
    if not md_path.exists():
        print(f"错误：文件不存在 {md_file}")
        sys.exit(1)

    # 读取并预处理 Markdown 内容
    with open(md_path, "r", encoding="utf-8") as f:
        md_content = f.read()

    md_content = preprocess_markdown(md_content)

    # 使用临时文件保存预处理后的 Markdown
    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False, encoding="utf-8") as f:
        temp_md_file = f.name
        f.write(md_content)

    # 使用临时文件保存 LaTeX 头部
    with tempfile.NamedTemporaryFile(mode="w", suffix=".tex", delete=False, encoding="utf-8") as f:
        header_file = f.name
        f.write(custom_header if custom_header else LATEX_HEADER)

    # Lua filter：把 Markdown 的水平线元素转换成我们自定义的 LaTeX 宏
    with tempfile.NamedTemporaryFile(mode="w", suffix=".lua", delete=False, encoding="utf-8") as f:
        lua_filter_file = f.name
        f.write("function HorizontalRule(el)\n" "  return pandoc.RawBlock('latex', '\\\\mdHorizontalRule{}')\n" "end\n")

    try:
        original_md_path = md_path

        # 确定输出文件名
        if pdf_file is None:
            pdf_file = original_md_path.with_suffix(".pdf")
        else:
            pdf_file = Path(pdf_file).expanduser()
            if not pdf_file.is_absolute():
                pdf_file = (invocation_cwd / pdf_file).resolve()
            else:
                pdf_file = pdf_file.resolve()

        print(f"正在转换 {md_file} -> {pdf_file}")

        # 使用 pandoc 将 markdown 转换为 PDF (通过 XeLaTeX)
        cmd = [
            "pandoc",
            temp_md_file,
            "-o",
            str(pdf_file),
            "--pdf-engine=xelatex",
            f"--include-in-header={header_file}",
            f"--lua-filter={lua_filter_file}",
            "--standalone",
            # NOTE:
            # - yaml_metadata_block: 会把文中的 `---` 误判成 YAML front-matter 起始，
            #   进而触发 YAML parse exception 并让 pandoc 以非 0 退出
            # - multiline_tables: 会把 `--- ... ---` 片段误判成 multiline table，
            #   导致正文被放进极窄的 longtable 列里（出现“竖排/窄列”灾难）
            "--from=markdown-multiline_tables",
            "-V",
            "CJKmainfont=Noto Serif CJK SC",
            "-V",
            "documentclass=extarticle",
            "-V",
            "fontsize=14pt",  # 增大字体到 14pt，适合手机阅读
        ]

        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            cwd=original_md_path.parent,
        )

        if result.returncode != 0:
            print("错误：转换失败")
            print(f"标准输出：{result.stdout}")
            print(f"错误输出：{result.stderr}")
            sys.exit(1)

        print(f"✓ PDF 生成成功：{pdf_file}")
        print(f"  文件大小：{pdf_file.stat().st_size / 1024:.1f} KB")

    finally:
        # 清理临时文件
        try:
            os.unlink(temp_md_file)
            os.unlink(header_file)
            os.unlink(lua_filter_file)
        except Exception:
            pass


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法：python md2pdf_latex.py <markdown文件> [输出pdf文件]")
        print("示例：python md2pdf_latex.py report.md")
        print("示例：python md2pdf_latex.py report.md output.pdf")
        sys.exit(1)

    md_file = sys.argv[1]
    pdf_file = sys.argv[2] if len(sys.argv) > 2 else None

    md_to_pdf(md_file, pdf_file)
