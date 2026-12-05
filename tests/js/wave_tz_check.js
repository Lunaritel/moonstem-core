// The wave's day buckets must not depend on the time zone. Run: node tests/js/wave_tz_check.js
// (It switches zones itself: Node re-reads process.env.TZ when it changes, on every platform.)
"use strict";
const assert = require("assert");
const path = require("path");
const Shapes = require(path.join(__dirname, "..", "..", "moonstem", "studio", "web", "shapes.js"));
for (const tz of ["Pacific/Kiritimati", "Pacific/Auckland", "Asia/Kolkata", "America/Toronto", "Pacific/Pago_Pago", "UTC"]) {
  process.env.TZ = tz;
  // three notes at local noon on Dec 1, 2 and 3 in this zone: three bars, named Dec 1, 2, 3
  const at = (d) => new Date(2026, 11, d, 12, 0, 0).getTime() / 1000;
  const created = Float64Array.from([at(1), at(2), at(3)]);
  const w = Shapes.build("wave", { N: 3, group: new Int32Array(3), stub: new Uint8Array(3), created, seed: 1 });
  assert.deepStrictEqual(Array.from(w.binOf), [0, 1, 2], tz + ": one bar per day");
  assert.strictEqual(w.bins[0].text, "Dec 1 · 1 note", tz + ": " + w.bins[0].text);
  assert.strictEqual(w.bins[2].text, "Dec 3 · 1 note", tz + ": " + w.bins[2].text);
}
console.log("wave tz ok");
