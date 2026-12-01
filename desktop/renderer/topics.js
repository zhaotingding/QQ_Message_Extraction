import {button, el} from "./controls.js";
import {reportFrame, showEdition} from "./report-frame.js";

export function topicReader(container, app) {
    let visible = false, generation = 0, timer, pending = false, reports = [];
    let initialized = false, dirty = false;
    const name = el("input", {type:"text", maxLength:64, ariaLabel:"主题名称", placeholder:"留空取首个匹配词"});
    const words = el("textarea", {rows:2, ariaLabel:"匹配关键词", placeholder:"例如：Ollama、vLLM、端侧模型"});
    const suggestions = el("div", {className:"topic-options"});
    const saved = el("nav", {className:"topic-list", ariaLabel:"已保存的主题报"});
    const note = el("p", {className:"reader-meta", role:"status"});
    const detail = el("article", {className:"topic-article"});
    const frame = reportFrame("主题报图文版");
    const empty = el("p", {className:"reader-meta"});
    const generate = el("button", {type:"submit", textContent:"生成主题报"});
    const rebuild = button("重编全文", () => update(true));
    const save = button("保存匹配词", saveWords);
    const refresh = button("刷新", () => load(true));
    const open = button("打开完整 HTML", async () => {
        const item=selected();
        if (item?.revision) {
            try { await app.call("reader.openTopicHtml", {key:item.topic_key}); }
            catch (error) { app.notify(error.message); }
        }
    });
    const add = button("新建主题", () => { choose(""); words.focus(); });
    const form = el("form", {},
        el("label", {}, "主题名称", name),
        el("label", {}, "匹配词（任一命中）", words),
        el("small", {}, "逗号、顿号或换行分隔。留空时按主题名称匹配。"),
        el("div", {className:"toolbar"}, save, generate, rebuild));
    form.onsubmit = event => {
        event.preventDefault();
        void update(false);
    };
    const sidebar = el("aside", {className:"panel topic-side"},
        el("div",{className:"topic-head"},el("h3",{},"我的主题报"),add),saved,form,
        el("h3",{},"近期热点"),el("small",{},"点选可加入匹配词"),suggestions,note);
    detail.append(el("div",{className:"toolbar topic-head"},refresh,open),empty,frame);
    container.append(el("div",{className:"topic-layout"},sidebar,detail));

    const normalized = value => value.trim().normalize("NFKC").toLowerCase();
    const terms = () => words.value.split(/[，,、;；\n]/).map(s=>s.trim()).filter(Boolean);
    const topicName = () => name.value.trim() || terms()[0] || "";
    const selected = () => reports.find(r=>r.topic_key===normalized(topicName()) || r.name===topicName());
    function choose(value) {
        initialized = true;
        dirty = false;
        const item = reports.find(r => r.topic_key === normalized(value) || r.name === value);
        name.value = item?.name || value;
        words.value = (item?.work_keywords || item?.keywords || []).join("、");
        app.state.topicName = name.value;
        note.textContent = item?.note || "";
        render();
    }
    function render() {
        const item = selected();
        const running = item?.state === "running";
        const title = topicName();
        generate.disabled = !title || pending || running;
        generate.textContent = running ? "正在更新…" : item?.has_pending ? "继续更新" : item?.revision ? "增量更新" : "生成主题报";
        rebuild.hidden = !item?.revision;
        rebuild.disabled = pending || running || !!item?.has_pending;
        save.disabled = !title || pending || !!item?.has_pending;
        add.disabled = name.disabled = words.disabled = pending;
        open.disabled = !item?.revision;
        open.hidden = !item?.revision;
        for (const entry of saved.querySelectorAll("button")) {
            entry.disabled = pending;
            entry.setAttribute("aria-pressed", String(item?.topic_key === entry.dataset.key));
        }
        const active = new Set(terms().map(normalized));
        for (const option of suggestions.querySelectorAll("button")) {
            option.disabled = pending;
            option.setAttribute("aria-pressed",String(active.has(normalized(option.dataset.name))));
        }
        frame.hidden = !item?.revision;
        empty.hidden = !frame.hidden;
        if (!frame.hidden) showEdition(frame,"topic",item.topic_key,item.revision + "/" + (item.keywords || []).join("、"));
        else empty.textContent = title ? "生成后可在这里阅读图文主题报。" : "输入热点词，或选择一份已保存的主题报。";
    }

    async function load(includeCandidates = false) {
        const id = ++generation;
        clearTimeout(timer);
        try {
            const data = await app.call("reader.topics", {candidates:includeCandidates});
            if (!visible || generation!==id) return;
            reports = data.reports;
            saved.replaceChildren(...reports.map(r => {
                const entry = button(r.name, () => choose(r.name), {className: "topic-entry"});
                entry.dataset.key = r.topic_key;
                return entry;
            }));
            if (includeCandidates) {
                suggestions.replaceChildren(...data.candidates.map(c => {
                    const option = button(c.name, () => {
                        const list = terms();
                        const exists = list.some(t => normalized(t) === normalized(c.name));
                        words.value = (exists ? list.filter(t => normalized(t) !== normalized(c.name)) : [...list, c.name]).join("、");
                        edited();
                    }, {title:c.days+" 份日报 · 出现 "+c.mentions+" 次"});
                    option.dataset.name = c.name;
                    return option;
                }));
                if (!data.candidates.length) suggestions.textContent = "暂无候选";
            }
            if (!initialized && !dirty) choose(app.state.topicName || reports[0]?.name || "");
            else render();
            if (!dirty && !pending && selected()?.note) note.textContent = selected().note;
            if (reports.some(r => r.state === "running")) timer = setTimeout(() => load(), 1500);
        } catch (error) {
            if (visible && generation===id) note.textContent = error.message;
        }
    }
    function edited() {
        initialized = dirty = true;
        note.textContent = "";
        render();
    }
    name.oninput = words.oninput = edited;

    async function saveWords() {
        if (!topicName() || pending) return;
        const payload = {name:topicName(),keywords:terms(),revision:selected()?.revision || 0};
        pending = true;
        render();
        try {
            const result = await app.call("reader.saveTopicKeywords",payload);
            if (!visible) return;
            await load();
            if (!visible) return;
            choose(result.name);
            note.textContent = "匹配词已保存。";
        } catch (error) {
            if (visible) note.textContent = error.message;
        } finally {
            pending = false;
            if (visible) render();
        }
    }
    async function update(full) {
        const topic = topicName(), item = selected();
        if (!topic || pending || item?.state==="running") return;
        const request = {name:topic,confirmed:true,rebuild:full};
        if (!item?.has_pending) request.keywords = terms();
        pending = true;
        render();
        try {
            const scope = full ? "重新读取全部匹配日报，成功后替换当前成稿" : "结合原稿汇总新增或已修订的匹配日报";
            if (!await app.confirm(full?"重编主题报":"更新主题报","使用当前摘要 API 为「"+topic+"」"+scope+"。材料较多时会分批计费。") || !visible) return;
            let res = await app.call("reader.topicUpdate",request);
            if (res.state==="confirm_retry") {
                if (!await app.confirm("重新提交本批材料",res.note) || !visible) return;
                res = await app.call("reader.topicUpdate",{...request,repeat:true});
            }
            if (!visible) return;
            await load();
            if (!visible) return;
            choose(res.name);
            note.textContent = res.note;
        } catch (error) {
            if (visible) note.textContent = error.message;
        } finally {
            pending = false;
            if (visible) render();
        }
    }
    return {
        show() { visible = true; void load(true); },
        hide() { visible = false; generation++; clearTimeout(timer); },
    };
}
