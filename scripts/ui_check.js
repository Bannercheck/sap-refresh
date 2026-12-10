#!/usr/bin/env node
// Arayüz denetimi (Playwright, Chromium): demo veriye karşı uygulamayı kendisi başlatır,
// sayfaları 1280 ve 360 px genişlikte, açık ve koyu temada dolaşır ve şunları ölçer:
//   (a) yatay kaydırma yok: document.documentElement.scrollWidth <= innerWidth
//   (b) görünür her a, button, input, select, textarea, summary en az 44x44 px
//   (c) görünür metin kontrastı >= 4.5 (büyük metinde 3); yarı saydam arka planlar atalarla
//       birleştirilir, renk geçişlerinde en kötü durak alınır; içerikli ::before/::after
//       sahte öğeleri de kendi zeminleriyle ölçülür
// Kapalı <details> öğesi olan sayfalar, hepsi açılarak ikinci kez denetlenir (<sayfa>-details).
//   (d) sayfada emoji yok
// İhlal varsa 1 ile çıkar. Ekran görüntüleri: <out>/<sayfa>-<genişlik>-<tema>.png (2x).
//
//   node scripts/ui_check.js [--out data/ui_check]
//
// Python Playwright paketi bu ortamda yok; bu yüzden betik Node'dadır. Demo veri ve sunucu
// scripts/seed_demo.py ile (python3) üretilir; parola yalnızca o sürecin çıktısından okunur.

"use strict";
const { spawn } = require("child_process");
const fs = require("fs");
const net = require("net");
const os = require("os");
const path = require("path");
const { chromium } = require("playwright");

const ROOT = path.resolve(__dirname, "..");
const WIDTHS = [1280, 360];
const SCHEMES = ["light", "dark"];

function parseArgs(argv) {
  const out = { out: path.join(ROOT, "data", "ui_check") };
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--out") out.out = path.resolve(argv[++i]);
    else if (argv[i].startsWith("--out=")) out.out = path.resolve(argv[i].slice(6));
    else throw new Error(`Bilinmeyen argüman: ${argv[i]}`);
  }
  return out;
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

function startServer(dataDir, port, extra = []) {
  const child = spawn("python3", [path.join(ROOT, "scripts", "seed_demo.py"),
    "--data", dataDir, "--port", String(port), ...extra],
    { cwd: ROOT, stdio: ["ignore", "pipe", "pipe"] });
  let stderr = "";
  child.stderr.on("data", (d) => { stderr += d; });
  const seeded = new Promise((resolve, reject) => {
    let buf = "";
    child.stdout.on("data", (d) => {
      buf += d;
      const nl = buf.indexOf("\n");
      if (nl >= 0) resolve(JSON.parse(buf.slice(0, nl)));
    });
    child.on("exit", (code) => reject(new Error(`seed_demo.py çıktı (${code}): ${stderr}`)));
  });
  return { child, seeded };
}

async function waitHttp(url, ms) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    try {
      const r = await fetch(url, { redirect: "manual" });
      if (r.status < 500) return;
    } catch (e) { /* henüz açılmadı */ }
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error(`Sunucu açılmadı: ${url}`);
}

// Sayfa içinde çalışır: ihlalleri döner.
function audit() {
  const out = [];
  const describe = (el) => {
    let s = el.tagName.toLowerCase();
    if (el.id) s += `#${el.id}`;
    const cls = (el.getAttribute("class") || "").trim().split(/\s+/).filter(Boolean);
    if (cls.length) s += "." + cls.slice(0, 2).join(".");
    const text = String(el.innerText || el.value || el.getAttribute("aria-label") || "").trim()
      .replace(/\s+/g, " ").slice(0, 40);
    return text ? `${s} "${text}"` : s;
  };
  const docW = document.documentElement.scrollWidth;
  const docH = document.documentElement.scrollHeight;
  const visible = (el) => {
    const cs = getComputedStyle(el);
    if (cs.visibility === "hidden" || cs.display === "none") return null;
    const r = el.getBoundingClientRect();
    if (r.width <= 1 || r.height <= 1) return null;   // görsel olarak gizli (visually-hidden)
    const left = r.left + scrollX, top = r.top + scrollY;
    if (left + r.width <= 0 || top + r.height <= 0 || left >= docW || top >= docH) return null;
    return r;
  };

  // (a)
  if (document.documentElement.scrollWidth > innerWidth) {
    out.push(`yatay kaydırma: scrollWidth ${document.documentElement.scrollWidth} > ${innerWidth}`);
  }

  // (b)
  for (const el of document.querySelectorAll("a, button, input, select, textarea, summary")) {
    if (el.type === "hidden") continue;
    const r = visible(el);
    if (!r) continue;
    if (r.width < 44 - 0.01 || r.height < 44 - 0.01) {
      out.push(`hedef küçük ${Math.round(r.width)}x${Math.round(r.height)}: ${describe(el)}`);
    }
  }

  // (c)
  const parse = (str) => {
    const m = str.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(/[\s,\/]+/).filter(Boolean).map(parseFloat);
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  };
  const over = (top, bottom) => {
    const a = top.a + bottom.a * (1 - top.a);
    if (a === 0) return { r: 0, g: 0, b: 0, a: 0 };
    const mix = (c) => (top[c] * top.a + bottom[c] * bottom.a * (1 - top.a)) / a;
    return { r: mix("r"), g: mix("g"), b: mix("b"), a };
  };
  const lum = (c) => {
    const ch = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * ch(c.r) + 0.7152 * ch(c.g) + 0.0722 * ch(c.b);
  };
  const ratio = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  const gradientStops = (img) => {
    if (!img || img === "none") return [];
    return (img.match(/rgba?\([^)]+\)/g) || []).map(parse);
  };
  // Tuval rengi: kökte opak arka plan yoksa tarayıcının varsayılanı.
  const canvas = matchMedia("(prefers-color-scheme: dark)").matches &&
    getComputedStyle(document.documentElement).colorScheme.includes("dark")
    ? { r: 18, g: 18, b: 18, a: 1 } : { r: 255, g: 255, b: 255, a: 1 };
  const backgrounds = (el) => {
    const chain = [];
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) chain.unshift(n);
    let set = [canvas];
    let opacity = 1;
    for (const n of chain) {
      const cs = getComputedStyle(n);
      opacity *= parseFloat(cs.opacity);
      const bg = parse(cs.backgroundColor);
      if (bg && bg.a > 0) set = set.map((c) => over(bg, c));
      const stops = gradientStops(cs.backgroundImage);
      if (stops.length) {
        const next = [];
        for (const c of set) for (const s of stops) next.push(over(s, c));
        const seen = new Set();
        set = next.filter((c) => { const k = [c.r, c.g, c.b].map(Math.round).join(); return !seen.has(k) && seen.add(k); });
      }
    }
    return { set, opacity };
  };
  // Sahte öğe (::before/::after) kendi zeminini ve opaklığını öğenin zinciri üstüne ekler.
  const layer = (base, cs) => {
    let set = base.set;
    const bg = parse(cs.backgroundColor);
    if (bg && bg.a > 0) set = set.map((c) => over(bg, c));
    const stops = gradientStops(cs.backgroundImage);
    if (stops.length) set = set.flatMap((c) => stops.map((st) => over(st, c)));
    return { set, opacity: base.opacity * parseFloat(cs.opacity) };
  };
  const measure = (cs, bgs, label) => {
    const size = parseFloat(cs.fontSize);
    const bold = parseInt(cs.fontWeight, 10) >= 700;
    const large = size >= 24 || (size >= 18.66 && bold);
    const need = large ? 3 : 4.5;
    let fg = parse(cs.color);
    fg = { ...fg, a: fg.a * bgs.opacity };
    let worst = Infinity, worstBg = null;
    for (const bg of bgs.set) {
      const r = ratio(over(fg, bg), bg);
      if (r < worst) { worst = r; worstBg = bg; }
    }
    if (worst < need) {
      const hex = (c) => "#" + [c.r, c.g, c.b].map((v) => Math.round(v).toString(16).padStart(2, "0")).join("");
      out.push(`kontrast ${worst.toFixed(2)} < ${need} (${hex(over(fg, worstBg))} / ${hex(worstBg)}): ${label}`);
    }
  };
  for (const el of document.querySelectorAll("body *")) {
    if (["SCRIPT", "STYLE", "SVG", "svg", "use", "TITLE"].includes(el.tagName)) continue;
    if (!visible(el)) continue;
    const own = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
    const isField = ["INPUT", "SELECT", "TEXTAREA"].includes(el.tagName) && el.type !== "hidden";
    let base = null;
    if (own || isField) {
      base = backgrounds(el);
      measure(getComputedStyle(el), base, describe(el));
    }
    for (const pseudo of ["::before", "::after"]) {
      const pcs = getComputedStyle(el, pseudo);
      const content = pcs.content;
      if (!content || content === "none" || content === "normal" || content === '""' ||
          content === "''" || pcs.display === "none" || pcs.visibility === "hidden") continue;
      base = base || backgrounds(el);
      measure(pcs, layer(base, pcs), `${describe(el)} ${pseudo} ${content.slice(0, 30)}`);
    }
  }

  // (d)
  const EMOJI = /[\p{Extended_Pictographic}\u{1F1E6}-\u{1F1FF}\u{FE0F}]/u;
  const texts = [document.title, document.body.innerText];
  for (const el of document.querySelectorAll("[aria-label], [title], [alt], [placeholder]")) {
    for (const a of ["aria-label", "title", "alt", "placeholder"]) texts.push(el.getAttribute(a) || "");
  }
  for (const t of texts) {
    const m = t.match(EMOJI);
    if (m) { out.push(`emoji: ${JSON.stringify(m[0])}`); break; }
  }
  return out;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  fs.mkdirSync(args.out, { recursive: true });
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "ui-check-"));
  const port = await freePort();
  const base = `http://127.0.0.1:${port}`;
  const { child, seeded } = startServer(path.join(tmp, "demo"), port);
  // Katalog ekranının kilitsiz hali: açık çalıştırması olmayan ikinci demo sunucu.
  const port2 = await freePort();
  const base2 = `http://127.0.0.1:${port2}`;
  const server2 = startServer(path.join(tmp, "demo-catalog"), port2, ["--catalog-only"]);
  // Dashboard'un boş hali: hiç çalıştırması olmayan üçüncü demo sunucu.
  const port3 = await freePort();
  const base3 = `http://127.0.0.1:${port3}`;
  const server3 = startServer(path.join(tmp, "demo-empty"), port3, ["--empty"]);
  let browser;
  let violations = 0;
  try {
    const demo = await seeded;
    const demo2 = await server2.seeded;
    const demo3 = await server3.seeded;
    await waitHttp(`${base}/login`, 30000);
    await waitHttp(`${base2}/login`, 30000);
    await waitHttp(`${base3}/login`, 30000);
    const r = demo.runs;
    const pages = [
      // Dashboard fazları <details>: checkWithDetails kapalı hâli, sonra hepsi açık hâli (-details) denetler.
      ["dashboard-running", "/"],
      ["runs", "/runs"],
      ["run-waiting", `/runs/${r.waiting}`],
      ["run-failed", `/runs/${r.failed}`],
      ["run-restore", `/runs/${r.restore}`],
      ["run-done", `/runs/${r.done}`],
      ["run-running", `/runs/${r.running}`],
      ["diff", `/runs/${r.failed}/diff/rfc_tablolari`],
      ["report", `/runs/${r.done}/report`],
      ["audit", `/runs/${r.done}/audit`],
      ["systems", "/systems"],
      ["system-new", "/systems/new"],
      ["system-edit", `/systems/${demo.sid}`],
      ["catalog-locked", "/catalog"],
      ["catalog-step-locked", "/catalog/local/yerel_lisans_kontrolu"],
      ["admin-users", "/admin/users"],
      ["admin-user-locked", "/admin/users/ali"],
      ["admin-user-disabled", "/admin/users/veli"],
      ["admin-user-self", `/admin/users/${demo.user}`],
      ["password", "/password"],
      ["update-unavailable", "/admin/update"],
    ];
    browser = await chromium.launch();
    for (const width of WIDTHS) {
      for (const scheme of SCHEMES) {
        const ctx = await browser.newContext({ viewport: { width, height: 900 },
          deviceScaleFactor: 2, colorScheme: scheme, reducedMotion: "reduce" });
        const page = await ctx.newPage();
        const errors = [];
        page.on("console", (m) => { if (m.type() === "error") errors.push(m.text().slice(0, 200)); });
        // expectStatus: sayfanın bilerek döndüğü HTTP durumu (ör. hatalı form 422); tarayıcının
        // bu durum için yazdığı konsol satırı ihlal sayılmaz.
        const check = async (name, url, expectStatus) => {
          if (url) await page.goto(url.startsWith("http") ? url : base + url,
            { waitUntil: "networkidle" });
          const found = await page.evaluate(audit);
          for (const e of errors.splice(0)) {
            if (expectStatus && e.includes(`status of ${expectStatus} `)) continue;
            found.push(`konsol hatası: ${e}`);
          }
          const file = path.join(args.out, `${name}-${width}-${scheme}.png`);
          // caret: "initial": Playwright imleci satır içi stille gizler; CSP bunu engeller ve
          // htmx yoklaması bu stili kopyaladığında konsola sahte CSP hatası düşer.
          await page.screenshot({ path: file, fullPage: true, caret: "initial" });
          const tag = `${name} ${width} ${scheme}`;
          if (found.length) {
            violations += found.length;
            for (const v of found) console.log(`İHLAL  ${tag}: ${v}`);
          } else {
            console.log(`tamam  ${tag}`);
          }
        };
        await page.goto(`${base}/login`, { waitUntil: "networkidle" });
        await check("login");
        await page.fill("#username", demo.user);
        await page.fill("#password", demo.password);
        await Promise.all([page.waitForURL(`${base}/`), page.click("button[type=submit]")]);
        const checkWithDetails = async (name, url) => {
          await check(name, url);
          const opened = await page.evaluate(() => {
            const closed = [...document.querySelectorAll("details:not([open])")];
            for (const d of closed) d.open = true;
            return closed.length;
          });
          if (opened) await check(`${name}-details`);
        };
        for (const [name, url] of pages) await checkWithDetails(name, url);
        // Hatalı form: geçersiz değerlerle gönderilir; alan bazında hatalar ve korunan değerler.
        await page.goto(`${base}/systems/new`, { waitUntil: "networkidle" });
        await page.fill("#f-sid", "x1");
        await page.fill("#f-host", "kötü host");
        await page.fill("#f-client", "1");
        await Promise.all([page.waitForNavigation({ waitUntil: "networkidle" }),
          page.click("form.system-form button[type=submit]")]);
        await check("system-new-errors", null, 422);
        // Bağlantı kurulumu: hatalı HANA girdisi (alan bazında hata) ve onaysız host'ta sınama
        // (hata bandı). Demo sunucu hiçbir host'a bağlanmaz: ikisi de bağlantıdan önce durur.
        await page.goto(`${base}/systems/${demo.sid}`, { waitUntil: "networkidle" });
        await page.fill("#f-db_user", "SYSTEM;id");
        await page.fill("#f-hostport", "hana01");
        await Promise.all([page.waitForNavigation({ waitUntil: "networkidle" }),
          page.click("form[action$='/hana-key'] button[type=submit]")]);
        await check("system-hana-errors", null, 422);
        await Promise.all([page.waitForNavigation({ waitUntil: "networkidle" }),
          page.click("form[action$='/test'] button[type=submit]")]);
        await check("system-test-error");
        // Kullanıcı ekle: hatalı form (alan bazında hatalar, 422).
        await page.goto(`${base}/admin/users`, { waitUntil: "networkidle" });
        await page.fill("#f-name", "Kötü Ad");
        await page.fill("#f-password", "kisa");
        await page.fill("#f-password2", "baska");
        await Promise.all([page.waitForNavigation({ waitUntil: "networkidle" }),
          page.click("form.user-form button[type=submit]")]);
        await check("admin-users-errors", null, 422);
        // Parolamı değiştir: zorunlu hâli (geçici parolalı kullanıcı; parola değiştirilmez).
        await Promise.all([page.waitForURL(`${base}/login`), page.click(".logout-form button")]);
        await page.fill("#username", demo.temp_user);
        await page.fill("#password", demo.temp_password);
        await Promise.all([page.waitForURL(`${base}/password`), page.click("button[type=submit]")]);
        await check("password-forced");
        // Katalog (kilitsiz, ikinci sunucu). Çerezler porta bağlı olmadığından oturum
        // burada ikinci sunucuya geçer; bu bağlamın son adımıdır.
        await page.goto(`${base2}/login`, { waitUntil: "networkidle" });
        await page.fill("#username", demo2.user);
        await page.fill("#password", demo2.password);
        await Promise.all([page.waitForURL(`${base2}/`), page.click("button[type=submit]")]);
        await checkWithDetails("catalog", `${base2}/catalog`);
        await checkWithDetails("catalog-step", `${base2}/catalog/local/yerel_lisans_kontrolu`);
        // Hatalı form: alan bazında hatalar (422); hiçbir şey kaydedilmez.
        await page.goto(`${base2}/catalog`, { waitUntil: "networkidle" });
        await page.fill("#f-title", "ab");
        await page.selectOption("#f-phase", "pre");
        await page.selectOption("#f-after", "scc4");
        await Promise.all([page.waitForNavigation({ waitUntil: "networkidle" }),
          page.click("form.catalog-form button[type=submit]")]);
        await check("catalog-errors", null, 422);
        // Bağımlılık reddi: rfc_import açıkken rfc_export kapatılamaz (hata bandı, 422).
        await Promise.all([page.waitForNavigation({ waitUntil: "networkidle" }),
          page.click("form[action='/catalog/steps/rfc_export/disable'] button[type=submit]")]);
        await check("catalog-dependency-error", null, 422);
        // Güncelleme: kullanılabilir (süren çalıştırma yok), sonra hatalı form (422; dosya
        // yazılmadan reddedilir).
        await checkWithDetails("update", `${base2}/admin/update`);
        await page.fill("#f-sha256", "abc");
        await page.fill("#f-password", "yanlis-parola");
        await page.setInputFiles("#f-package", { name: "paket.tar.gz", mimeType: "application/gzip",
          buffer: Buffer.from("deneme") });
        await Promise.all([page.waitForNavigation({ waitUntil: "networkidle" }),
          page.click("form.update-form button[type=submit]")]);
        await check("update-errors", null, 422);
        // Dashboard dolu, süren çalıştırma yok (yalnızca tamamlanmış çalıştırma).
        await checkWithDetails("dashboard-done", `${base2}/`);
        // Dashboard kartından Kapat: aynı faz açık gelir, başarı bandı; sonra geri Aç (sonraki
        // genişlik/tema aynı sunucuyu kullanır).
        await page.goto(`${base2}/?faz=pre`, { waitUntil: "networkidle" });
        await Promise.all([page.waitForNavigation({ waitUntil: "networkidle" }),
          page.click("#step-pre-spnego form button[type=submit]")]);
        await check("dashboard-toggled", null);
        await Promise.all([page.waitForNavigation({ waitUntil: "networkidle" }),
          page.click("#step-pre-spnego form button[type=submit]")]);
        // Kural reddi Dashboard'dan: hata bandı, faz açık.
        await Promise.all([page.waitForNavigation({ waitUntil: "networkidle" }),
          page.click("#step-pre-rfc_export form button[type=submit]")]);
        await check("dashboard-toggle-error", null);
        // Dashboard boş: hiç çalıştırma yok (üçüncü sunucu).
        await page.goto(`${base3}/login`, { waitUntil: "networkidle" });
        await page.fill("#username", demo3.user);
        await page.fill("#password", demo3.password);
        await Promise.all([page.waitForURL(`${base3}/`), page.click("button[type=submit]")]);
        await checkWithDetails("dashboard-empty", `${base3}/`);
        // Güncelleme: önceki sürüm ve "geri dönüldü" sonucu (günlük satırlarıyla).
        await checkWithDetails("update-result", `${base3}/admin/update`);
        await ctx.close();
      }
    }
  } finally {
    if (browser) await browser.close();
    child.kill("SIGTERM");
    server2.child.kill("SIGTERM");
    server3.child.kill("SIGTERM");
    fs.rmSync(tmp, { recursive: true, force: true });
  }
  console.log(`\n${violations} ihlal; ekran görüntüleri: ${args.out}`);
  return violations ? 1 : 0;
}

main().then((code) => process.exit(code), (err) => { console.error(err); process.exit(2); });
