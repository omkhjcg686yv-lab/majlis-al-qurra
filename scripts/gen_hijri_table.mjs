#!/usr/bin/env node
// يولّد جدول أم القرى (أطوال شهور كل سنة هجرية) بصيغة Python — من ICU نفسه،
// مش من جدول محفوظ ولا من ذاكرة حد.
//
// الاستخدام:
//   node scripts/gen_hijri_table.mjs            # 1440–1465
//   node scripts/gen_hijri_table.mjs 1440 1470  # مدى أوسع
//
// المخرَج بيتلزق في bot/web/community_extras.py مكان HIJRI_BASE و
// HIJRI_FIRST_YEAR و HIJRI_MONTH_MASKS. والسكربت بيتحقق من الجدول قبل ما يطبعه:
// بيعدّ الأيام كلها ويقارنها بـICU يوم بيوم، ولو فيه أي اختلاف بيفشل.

const startYear = Number(process.argv[2] || 1440);
const endYear = Number(process.argv[3] || startYear + 25);
if (!Number.isInteger(startYear) || !Number.isInteger(endYear) || endYear < startYear) {
  console.error("استخدم: node scripts/gen_hijri_table.mjs <أول سنة> <آخر سنة>");
  process.exit(1);
}

const fmt = new Intl.DateTimeFormat("en-u-ca-islamic-umalqura", {
  day: "numeric",
  month: "numeric",
  year: "numeric",
  timeZone: "Africa/Cairo",
});

function hijri(date) {
  const out = {};
  for (const part of fmt.formatToParts(date)) {
    if (part.type === "day" || part.type === "month" || part.type === "year") {
      out[part.type] = Number(part.value);
    }
  }
  return out;
}

// ١ محرم ١٤٤٠ = 2018-09-11 (بتوقيت القاهرة). بنمسح حواليها بهامش كفاية.
const anchor = Date.UTC(2018, 8, 11, 12);
const from = anchor - 400 * 864e5;
const to = anchor + (endYear - 1440 + 3) * 355 * 864e5;

const days = [];
for (let t = from; t <= to; t += 864e5) {
  const d = new Date(t);
  const h = hijri(d);
  days.push({ iso: d.toISOString().slice(0, 10), y: h.year, m: h.month, d: h.day });
}

const firstIndex = days.findIndex((x) => x.y === startYear && x.m === 1 && x.d === 1);
if (firstIndex < 0) {
  console.error(`مش لاقي ١ محرم ${startYear} في المدى الممسوح.`);
  process.exit(1);
}
const base = days[firstIndex];

const starts = new Map();
days.forEach((x, i) => {
  if (x.d === 1) starts.set(`${x.y}-${x.m}`, i);
});

const masks = [];
for (let y = startYear; y <= endYear; y += 1) {
  let mask = 0;
  for (let m = 1; m <= 12; m += 1) {
    const s = starts.get(`${y}-${m}`);
    const e = starts.get(`${y}-${m + 1}`) ?? starts.get(`${y + 1}-1`);
    if (s === undefined || e === undefined) {
      console.error(`سنة ${y} شهر ${m}: الحدود ناقصة، وسّع المدى.`);
      process.exit(1);
    }
    if (e - s === 30) mask |= 1 << (12 - m);
    else if (e - s !== 29) {
      console.error(`سنة ${y} شهر ${m}: طول غير متوقع ${e - s}`);
      process.exit(1);
    }
  }
  masks.push(mask);
}

// تحقق: نعيد بناء التاريخ من الجدول ونقارن مع ICU يوم بيوم.
function fromTable(date) {
  let delta = Math.round((Date.parse(`${date}T12:00:00Z`) - Date.parse(`${base.iso}T12:00:00Z`)) / 864e5);
  if (delta < 0) return null;
  for (let i = 0; i < masks.length; i += 1) {
    const mask = masks[i];
    let yearLen = 0;
    for (let m = 1; m <= 12; m += 1) yearLen += (mask >> (12 - m)) & 1 ? 30 : 29;
    if (delta < yearLen) {
      for (let m = 1; m <= 12; m += 1) {
        const len = (mask >> (12 - m)) & 1 ? 30 : 29;
        if (delta < len) return { y: startYear + i, m, d: delta + 1 };
        delta -= len;
      }
      return null;
    }
    delta -= yearLen;
  }
  return null;
}

let checked = 0;
let mismatches = 0;
for (const x of days) {
  const t = fromTable(x.iso);
  if (t === null) continue;
  checked += 1;
  if (t.y !== x.y || t.m !== x.m || t.d !== x.d) {
    mismatches += 1;
    if (mismatches <= 5) console.error(`اختلاف ${x.iso}: الجدول ${JSON.stringify(t)} · ICU ${x.y}-${x.m}-${x.d}`);
  }
}
if (mismatches > 0) {
  console.error(`الجدول غلط: ${mismatches} اختلاف من ${checked} يوم. مش هطبع حاجة.`);
  process.exit(1);
}

const [by, bm, bd] = base.iso.split("-").map(Number);
console.log(`# مولّد بـscripts/gen_hijri_table.mjs — متلمسوش بالإيد.`);
console.log(`# ${checked} يوم اتقارنوا مع ICU (islamic-umalqura): صفر اختلاف.`);
console.log(`HIJRI_BASE = date(${by}, ${bm}, ${bd})  # ١ محرم ${startYear}`);
console.log(`HIJRI_FIRST_YEAR = ${startYear}`);
console.log(`HIJRI_MONTH_MASKS: tuple[int, ...] = (`);
for (let i = 0; i < masks.length; i += 7) {
  console.log(`    ${masks.slice(i, i + 7).join(", ")},`);
}
console.log(`)`);
console.error(`تم: ${endYear - startYear + 1} سنة (${startYear}–${endYear}) · ${checked} يوم متحقق · صفر اختلاف.`);
