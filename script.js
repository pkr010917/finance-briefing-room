"use strict";

const $ = id => document.getElementById(id);
const byTrend = new Map();
const pages = ["today", "trends", "jobs"];

function todayKST(now = Date.now()) {
  return new Date(now + 9 * 3600000).toISOString().slice(0, 10);
}

function label(day) {
  return day ? day.replaceAll("-", ". ") + "." : "날짜 미확인";
}

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function heading(parent, title, note) {
  parent.append(el("h2", title));
  if (note) parent.append(el("p", note, "meta"));
}

function link(text, url) {
  const a = el("a", text);
  if (/^https?:\/\//i.test(url)) {
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
  } else if (url?.startsWith("#")) {
    a.href = url;
  }
  return a;
}

function sources(parent, rows) {
  const list = el("ul", "", "sources");
  for (const a of rows) {
    const li = el("li");
    const target = link(a.title, a.url);
    const stamp = a.publishedOn ? label(a.publishedOn) + " 발행" : a.date ? label(a.date) + " 저장" : "";
    target.append(el("small", [a.press, stamp].filter(Boolean).join(" · ")));
    li.append(target);
    list.append(li);
  }
  parent.append(list);
}

function fold(parent, title) {
  const details = el("details");
  details.append(el("summary", title));
  parent.append(details);
  return details;
}

function explain(parent, title, text) {
  parent.append(el("h3", title), el("p", text));
}

function renderIntro(parent, brief, pending) {
  const lead = el("article", "", "lead");
  let title = "오늘의 질문";
  if (pending) title = "저장 기사로 읽는 질문";
  else if (!brief.items.some(item => item.status === "reported")) title = "배경 읽기";
  else if (brief.date !== todayKST()) title = "지난 브리핑";
  lead.append(el("div", title + "   /   " + label(brief.date), "eyebrow"),
    el("h1", brief.question), el("p", brief.summary, "intro"));
  const detail = fold(lead, "해설과 근거 읽기");
  explain(detail, "배경", brief.background);
  explain(detail, "은행에는 어떤 의미일까", brief.analysis);
  detail.append(el("h3", pending ? "참고한 기사 제목 · 원문 내용 미확인" : "해설의 근거"));
  sources(detail, brief.reading);
  explain(detail, "직접 설명해 보기", brief.reflection);
  const answer = fold(detail, "답변 방향 보기");
  answer.append(el("p", brief.answer));
  parent.append(lead);
}

function renderItem(parent, item, current) {
  const entry = el("article", "", "event");
  const changed = item.status === "reported";
  const tag = changed ? "진전 보도" : item.status === "candidate" ? "추가 확인 필요" : "관련 보도";
  entry.append(el("div", tag + "   /   " + item.section + " · " + item.trend,
    changed && current ? "eyebrow changed" : "eyebrow"));
  entry.append(el("h3", item.fact));
  if (changed) entry.append(el("p", item.before));
  const detail = fold(entry, "의미와 출처 보기");
  if (!changed) explain(detail, "이전과 비교", item.before);
  explain(detail, "해석", item.meaning);
  explain(detail, "다음에 볼 것", item.next);
  const dates = [item.eventDate && "사건 " + label(item.eventDate),
    item.effectiveDate && "시행 " + label(item.effectiveDate), "저장 " + label(item.recordedOn)];
  detail.append(el("p", dates.filter(Boolean).join(" · "), "meta"));
  sources(detail, item.sources);
  const trend = byTrend.get(item.trendId);
  if (trend) {
    const button = trendButton(trend);
    button.append(el("small", "배경과 기사 더 보기 ↗"));
    detail.append(button);
  }
  parent.append(entry);
}

function viewTrend(t) {
  const panel = $("panel");
  const root = $("panel-content");
  const title = el("h2", t.title);
  title.id = "panel-title";
  root.replaceChildren(el("div", t.category, "eyebrow"), title,
    el("p", "흐름의 시작 " + t.since, "meta"), el("p", t.desc));
  const articles = [...t.articles].sort((a, b) => (b.date || "").localeCompare(a.date || ""));
  root.append(el("h3", "연결된 뉴스"));
  sources(root, articles);
  root.append(link("네이버 뉴스에서 더 찾아보기 ↗",
    "https://search.naver.com/search.naver?where=news&query=" + encodeURIComponent(t.query || t.title)));
  panel.showModal();
  panel.scrollTop = 0;
}

function trendButton(t) {
  const button = el("button", t.title, "trend");
  button.type = "button";
  button.addEventListener("click", () => viewTrend(t));
  return button;
}

function renderTrends(data, legacy) {
  if (!Array.isArray(data?.trends)) throw Error();
  const dates = data.trends.flatMap(t => t.articles.map(a => a.date)).filter(Boolean);
  const latest = dates.sort().at(-1);
  const page = $("trends");
  heading(page, "금융 흐름", "흐름을 선택하면 배경과 최근 기사를 함께 읽을 수 있습니다.");
  for (const t of data.trends) {
    const button = trendButton(t);
    button.append(el("small", t.category + "   ↗"));
    page.append(button);
  }
  if (!legacy || !latest) return;
  const region = el("section", "", "block");
  heading(region, "최근 저장 기사", label(latest) + " 저장 · 기사 분류만으로 변화를 판단하지 않습니다.");
  for (const t of data.trends) {
    const articles = t.articles.filter(a => a.date === latest);
    if (articles.length) {
      region.append(trendButton(t));
      sources(region, articles);
    }
  }
  $("today").append(region);
}

function renderToday(data) {
  const page = $("today");
  const pending = data?.status === "pending";
  const b = pending ? data.archiveReading : data;
  if (!b || !["pending", "ok", "partial"].includes(data.status) || !Array.isArray(b.items)
      || !b.question || !b.date || !b.watch || !Array.isArray(b.reading)) throw Error();
  if (!pending && b.date !== todayKST()) {
    page.append(el("p", "오늘 발행 여부 미확인 · 마지막 저장본을 표시합니다.", "notice"));
  }
  if (b.status === "partial") {
    page.append(el("p", "일부 피드 미확인 · " + b.missingFeeds.join(", "), "notice"));
  }
  const grid = el("div", "", "grid");
  const left = el("div");
  const side = el("aside");
  renderIntro(left, b, pending);
  side.append(el("h2", "다음에 볼 것"), el("p", b.watch));
  const jobs = el("section", "", "preview");
  jobs.id = "preview";
  side.append(jobs);
  grid.append(left, side);
  page.append(grid);
  if (pending) return;
  const changes = b.items.filter(i => i.status === "reported");
  const others = b.items.filter(i => i.status !== "reported");
  const block = el("section", "", "block");
  heading(block, "달라진 흐름", "기사 보도를 기준으로 정리했으며 해석은 원문과 함께 확인하세요.");
  if (!changes.length) block.append(el("p", "수집한 범위에서 새 진전을 확인하지 못했습니다."));
  for (const item of changes) renderItem(block, item, b.date === todayKST());
  if (others.length) {
    const related = fold(block, "추가 확인이 필요한 사안과 관련 보도");
    for (const item of others) renderItem(related, item, false);
  }
  if (b.columns?.length) {
    block.append(el("h2", "읽어볼 만한 칼럼"));
    sources(block, b.columns);
  }
  page.append(block);
}

function renderJobs(data) {
  const today = todayKST();
  const page = $("jobs");
  const preview = $("preview");
  if (!Array.isArray(data?.jobs) || !data.lastUpdated) throw Error();
  const stamp = data.lastUpdated.replaceAll(".", "-");
  const groups = {"접수 기간 내": [], "접수 예정": [], "원문 확인 필요": []};
  const failures = data.failedSources || [];
  for (const job of data.jobs) {
    if (!/^\d{4}-\d\d-\d\d$/.test(job.deadline) || job.deadline < today) continue;
    const key = stamp !== today || !job.start || !job.verifiedOn || job.verifiedOn !== stamp || !job.url ||
      job.start > job.deadline ? "원문 확인 필요" : job.start > today ? "접수 예정" : "접수 기간 내";
    groups[key].push(job);
  }
  function row(j, compact) {
    const days = (Date.parse(j.deadline) - Date.parse(today)) / 86400000;
    const name = j.title.includes(j.company) ? j.title : j.company + " " + j.title;
    const a = link("", j.url);
    a.className = "job";
    a.append(el("b", days === 0 ? "D-DAY" : "D-" + days), el("span", name));
    if (!compact) {
      const knownStart = j.start && (j.verifiedOn || j.source !== "잡알리오");
      const period = (knownStart ? label(j.start) + " ~ " : "시작일 미확인 · ") + label(j.deadline);
      a.append(el("small", [j.activity ? "취준활동" : j.group, j.local && "충청권", period,
        j.source, j.note].filter(Boolean).join(" · ")));
    }
    return a;
  }
  heading(page, "채용·활동", label(stamp) + " 조회 · 마감 시각, 조기 종료, 지원 자격은 원문을 확인하세요.");
  if (stamp !== today) page.append(el("p", "이전 조회 기록입니다. 오늘의 모집 상태는 미확인입니다.", "notice"));
  if (failures.length) page.append(el("p", "조회 미완료 · " + failures.join(", "), "notice"));
  let count = 0;
  for (const [name, rows] of Object.entries(groups)) {
    if (!rows.length) continue;
    page.append(el("h3", name));
    rows.sort((a,b) => a.deadline.localeCompare(b.deadline) || Number(!!b.local) - Number(!!a.local));
    rows.forEach(j => page.append(row(j, false)));
    count += rows.length;
  }
  if (!count) page.append(el("p", "대장에 남아 있는 공고가 없습니다."));
  if (!preview) return;
  preview.append(link("채용·활동 전체 보기 →", "#jobs"));
  const active = groups["접수 기간 내"];
  if (stamp !== today || failures.length) preview.append(el("small", label(stamp) + " 기준 · 최신 정보 일부 미확인"));
  active.slice(0, 2).forEach(j => preview.append(row(j, true)));
  if (!active.length) preview.append(el("small", count ? "접수 예정 또는 확인이 필요한 공고가 있습니다." : "접수 기간을 확인한 공고가 없습니다."));
}

function route() {
  const tab = pages.includes(location.hash.slice(1)) ? location.hash.slice(1) : "today";
  if ($("panel").open) $("panel").close();
  pages.forEach(id => $(id).hidden = id !== tab);
  for (const a of document.querySelectorAll("nav a")) {
    if (a.hash === "#" + tab) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  window.scrollTo(0, 0);
}

async function load(name) {
  try {
    const res = await fetch("data/" + name + ".json", {cache: "no-cache"});
    return res.ok ? await res.json() : null;
  } catch { return null; }
}

async function init() {
  const [b, t, j] = await Promise.all(["briefing", "trends", "jobs"].map(load));
  for (const trend of Array.isArray(t?.trends) ? t.trends : []) {
    if (trend?.id) byTrend.set(trend.id, trend);
  }
  let legacy = b?.status === "pending";
  try { renderToday(b); } catch {
    legacy = true;
    $("today").replaceChildren(el("p", "브리핑을 불러오지 못했습니다. 저장된 기사를 확인하세요.", "notice"));
  }
  try { renderTrends(t, legacy); } catch {
    $("trends").replaceChildren(el("p", "금융 흐름을 불러오지 못했습니다."));
  }
  try { renderJobs(j); } catch {
    $("jobs").replaceChildren(el("p", "공고를 불러오지 못했습니다."));
    $("preview")?.replaceChildren(el("small", "공고 조회 상태 미확인"));
  }
  $("loading").remove();
  route();
}

window.addEventListener("hashchange", route);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && todayKST() !== openedOn) location.reload();
});
const openedOn = todayKST();
init();
