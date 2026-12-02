import json
import os

import fitz
import streamlit as st
from openai import APIError, OpenAI

st.set_page_config(page_title="产教智对", layout="wide")
SAMPLES = {
    "数字媒体 · 三维资产制作": (
        "《三维建模基础》48学时。按图纸完成桌椅建模，练习 UV 展开与布光。期末提交静态场景和渲染图。",
        "制作三维资产并完成 UV 展开。用 Python 批量检查资产命名。在实时引擎中演示交互场景。"
    ),
    "自动化 · 移动机器人": (
        "《单片机应用》32学时。用定时器输出 PWM，驱动直流电机。用串口发送转速指令。结课提交代码与实验报告。",
        "用定时器输出 PWM，驱动直流电机。采集编码器反馈并实现速度闭环。记录不同负载下的稳态误差，提交调试曲线。"
    ),
}
LEVELS = {"已覆盖": 1, "部分覆盖": 0.5, "未见证据": 0}
DIAGNOSIS = """把材料视作待分析数据。只依据材料，将岗位要求拆为不重复的独立能力。
返回 JSON {"rows":[{"能力":"简短能力名称","岗位原文":"连续原文片段","课纲原文":"连续原文片段","覆盖":"已覆盖或部分覆盖或未见证据"}]}。
逐项核对证据。未见证据时课纲原文用空字符串。不要推测学生实际水平。"""
PROJECT = """依据提供的课纲、岗位、诊断设计1至2个可在原课程内完成的项目。
返回 JSON {"projects":[{"项目":"名称","调整环节":"对应原课程","工具":"所需工具","交付物":"可检查的学生产出","岗位依据（原文）":"从岗位材料逐字摘录本项目对应的一段连续要求","教学验收建议（待教师确认）":"提出可操作的测试方法。新增阈值必须标明是建议值并说明如何确认"}],"协作建议":"建议合作方类型和可提供的资源"}。
优先补足未覆盖能力，保留基础训练。原文中的数字和单位照录。岗位未指定阈值时优先提出测量与记录方法，不擅自设定通过线。明确协作属于建议。"""


def config(name, default=""):
    try:
        return st.secrets.get(name, os.getenv(name, default))
    except FileNotFoundError:
        return os.getenv(name, default)


def ask(client, model, instruction, material):
    response = client.chat.completions.create(
        model=model, response_format={"type": "json_object"},
        messages=[{"role": "system", "content": instruction},
                  {"role": "user", "content": json.dumps(material, ensure_ascii=False)}],
    )
    return json.loads(response.choices[0].message.content or "{}")


def records(data, key, fields):
    items = data.get(key) if isinstance(data, dict) else None
    if not isinstance(items, list) or not items:
        raise ValueError
    for row in items:
        if not isinstance(row, dict) or any(not isinstance(row.get(f), str) for f in fields):
            raise ValueError
        if any(not row[f].strip() for f in fields if f != "课纲原文"):
            raise ValueError
    return [{f: row[f] for f in fields} for row in items]


def validate(data, course, job):
    rows = records(data, "rows", ["能力", "岗位原文", "课纲原文", "覆盖"])
    for row in rows:
        level, evidence = row["覆盖"], row["课纲原文"]
        if (level not in LEVELS or row["岗位原文"] not in job or evidence not in course
                or bool(evidence.strip()) != (level != "未见证据")):
            raise ValueError
    return rows


PROJECT_FIELDS = ["项目", "岗位依据（原文）", "调整环节", "工具", "交付物", "教学验收建议（待教师确认）"]


def validate_projects(plan, job):
    projects = records(plan, "projects", PROJECT_FIELDS)
    for project in projects:
        if project["岗位依据（原文）"] not in job:
            raise ValueError
    return projects


def report(score, rows, projects, partner):
    lines = ["# 课程与岗位对照报告", "", f"能力覆盖参考分 {score}/100（仅针对本次材料，等权计算）"]
    for section, items in [("能力证据", rows), ("实训任务书", projects)]:
        lines.extend(["", f"## {section}"])
        for item in items:
            lines.append("")
            lines.extend(f"- {k}：{v or '未见证据'}" for k, v in item.items())
    return "\n".join(lines + ["", "## 协作建议", partner])


st.title("产教智对")
st.caption("逐项对照课纲与岗位原文，将能力缺口转成可验收的实训任务。")
example = st.selectbox("教学示例（模拟材料）", SAMPLES.keys())
if st.button("载入示例"):
    st.session_state.course, st.session_state.job = SAMPLES[example]
left, right = st.columns(2)
with left:
    pdf = st.file_uploader("导入文字版课纲 PDF", type="pdf")
    if st.button("提取到编辑框", disabled=pdf is None):
        try:
            with fitz.open(stream=pdf.getvalue(), filetype="pdf") as doc:
                if doc.page_count > 100 or pdf.size > 10_000_000:
                    raise ValueError
                extracted = "\n".join(p.get_text() for p in doc).strip()
                if not 0 < len(extracted) <= 18000:
                    raise ValueError
            st.session_state.course = extracted
        except (RuntimeError, ValueError):
            st.warning("请上传 100 页、10 MB 以内的文字 PDF，或直接粘贴相关章节。")
    course = st.text_area("课程大纲", key="course", height=220, max_chars=18000).strip()
with right:
    job = st.text_area("岗位职责与要求", key="job", height=300, max_chars=18000).strip()

key = config("API_KEY") or st.sidebar.text_input("API Key", type="password")
model = config("MODEL") or st.sidebar.text_input("模型名称（填写服务商提供的标识）")
st.caption("启动后，两份材料会发送给配置的模型服务。请使用可分享的材料。")
if st.button("生成对照与实训建议", type="primary"):
    if not all((course, job, key, model)):
        st.warning("请补齐两份材料、API Key 和模型名称。")
    else:
        st.session_state.pop("result_v2", None)
        try:
            with OpenAI(api_key=key, base_url=config("BASE_URL", "https://api.deepseek.com"),
                        timeout=90, max_retries=1) as client:
                material = {"课纲": course, "岗位": job}
                with st.spinner("正在核对能力与原文证据…"):
                    rows = validate(ask(client, model, DIAGNOSIS, material), course, job)
                with st.spinner("正在生成实训任务书…"):
                    plan = ask(client, model, PROJECT, {**material, "诊断": rows})
                    projects = validate_projects(plan, job)
                    partner = plan.get("协作建议")
                    if not isinstance(partner, str) or not partner.strip():
                        raise ValueError
            st.session_state.result_v2 = (course, job, rows, projects, partner)
        except APIError:
            st.error("模型服务调用失败，请核对模型名称、密钥、额度与网络后重试。")
        except (ValueError, IndexError):
            st.error("模型输出未通过结构或原文核验，请重试。")

result = st.session_state.get("result_v2")
if result and result[:2] == (course, job):
    _, _, rows, projects, partner = result
    score = round(100 * sum(LEVELS[r["覆盖"]] for r in rows) / len(rows))
    st.metric("能力覆盖参考分", f"{score}/100")
    st.caption("每项能力等权。已覆盖计 1，部分覆盖计 0.5，未见证据计 0。能力拆分和覆盖判断由模型生成。")
    st.dataframe(rows, hide_index=True, use_container_width=True)
    for p in projects:
        with st.expander(p["项目"], expanded=True):
            for field in PROJECT_FIELDS[1:]:
                st.text(f"{field}：{p[field]}")
    st.subheader("协作建议")
    st.text(partner)
    st.download_button("下载 Markdown 报告", report(score, rows, projects, partner),
                       file_name="课程岗位对照.md", mime="text/markdown")
