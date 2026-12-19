"""紧凑简谱 TXT 的解析：把数字简谱文本变成音符字典列表（pitch/label/phrase）。

只负责文本规则（调号行、`全程#`、八度括号、临时升降号），不参与音频对齐。
pitch_only 重新导出 read_compact，保持原有调用方式。
"""
import re


def read_compact(path):
    """Keep the printed grouping and accidentals, including octave brackets."""
    notes = []
    # 谱首的调号（1=C、1=#C、1 = bB 等）不是音符，先整段剔除再逐字解析。
    text = path.read_text(encoding="utf-8-sig")
    text = re.sub(r"1\s*[=＝]\s*[#♯b♭]?\s*[A-Ga-g][0-9]?", " ", text)
    # 括号栈保存配对符号与八度偏移。(67) 两个音都降八度；写在某个数字前的升降号只作用一次。
    brackets = {"(": (")", -1), "（": ("）", -1), "[": ("]", 1), "【": ("】", 1)}
    whole_sharp = False
    for line_no, line in enumerate(text.splitlines(), 1):
        if not notes and not whole_sharp and re.fullmatch(r"全程\s*[#♯＃]", line.strip()):
            whole_sharp = True
            continue
        current, stack, prefix, accidental = [], [], "", ""
        for c in line.strip():
            if c.isspace() or c == "|":
                continue
            elif c in brackets:
                stack.append(brackets[c])
                prefix += c
            elif c in "）)]】":
                if not stack or stack.pop()[0] != c or not current or prefix or accidental:
                    raise ValueError(f"Unmatched octave bracket on line {line_no}.")
                current[-1]["label"] += c
            elif c in "#♯b♭":
                if accidental:
                    raise ValueError(f"Two accidentals on line {line_no}.")
                accidental = c
            elif c in "1234567":
                alter = int(accidental in ("#", "♯")) - int(accidental in ("b", "♭"))
                p = 60 + (0, 2, 4, 5, 7, 9, 11)[int(c) - 1] + alter + 12 * sum(item[1] for item in stack)
                current.append(dict(pitch=p, label=prefix + accidental + c, phrase=line_no))
                prefix, accidental = "", ""
            else:
                raise ValueError(f"Unexpected {c!r} on line {line_no}.")
        if stack or prefix or accidental:
            raise ValueError(f"Incomplete note or octave bracket on line {line_no}.")
        notes.extend(current)
    if not notes:
        raise ValueError("Empty pitch sequence.")
    if whole_sharp:
        # 把谱首的全局升半音换算成固定 1=C 的逐音写法，字幕和简谱也显示实际演奏的音高。
        names = ("1", "#1", "2", "#2", "3", "4", "#4", "5", "#5", "6", "#6", "7")
        for note in notes:
            pitch = note["pitch"] + 1
            octave, degree = divmod(pitch - 60, 12)
            left, right = ("(", ")") if octave < 0 else ("[", "]")
            note.update(pitch=pitch, label=left * abs(octave) + names[degree] + right * abs(octave))
    return notes
