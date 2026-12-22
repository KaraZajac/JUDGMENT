// node --test site/test/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";
import { nextArguments } from "../src/lib/calendar.js";
import { caseTitle } from "../src/lib/format.js";

test("case names read normally, whichever source wrote them", () => {
  for (const [name, title] of [
    ["DOBBS v. JACKSON WOMEN'S HEALTH ORGANIZATION", "Dobbs v. Jackson Women's Health Organization"],
    ["NLRB v. JONES & LAUGHLIN STEEL CORP.", "NLRB v. Jones & Laughlin Steel Corp."],
    ["AT&T CORP. v. IOWA UTILITIES BD.", "AT&T Corp. v. Iowa Utilities Bd."],
    ["SMITH v. O'CONNOR, NAT'L ASS'N OF MFRS., LLC", "Smith v. O'Connor, Nat'l Ass'n of Mfrs., LLC"],
    ["MILLER-EL v. DRETKE", "Miller-El v. Dretke"],
    ["McCULLOCH v. MARYLAND", "McCulloch v. Maryland"],
    ["COOPER et al., MEMBERS OF THE BOARD OF DIRECTORS v. AARON et al.", "Cooper et al., Members of the Board of Directors v. Aaron et al."],
    ["Ex parte BAIN", "Ex parte Bain"],
    ["In re GAULT", "In re Gault"],
    ["FCC v. Brown", "FCC v. Brown"],
    ["RiseandShine Corporation v. PepsiCo, Inc.", "RiseandShine Corporation v. PepsiCo, Inc."],
    ["U.S. DOGE Service v. United States District Court", "U.S. DOGE Service v. United States District Court"],
    ["Marschner v. Marschner ", "Marschner v. Marschner"],
    [undefined, "(untitled case)"],
  ]) assert.equal(caseTitle(name), title);
});

test("the next arguments are the earliest ones still ahead", () => {
  const cases = ["2026-10-06", "2027-01-11", "2027-01-11", "2027-01-20", null].map((d) => ({ dates: d ? { scheduled_argument: d } : {} }));
  assert.deepEqual(nextArguments(cases, "2026-12-22"), { set: 3, label: "Next arguments", value: "Jan 11, 2027", sub: "Monday · 2 cases" });
  assert.deepEqual(nextArguments(cases, "2027-01-12"), { set: 1, label: "Next arguments", value: "Jan 20, 2027", sub: "Wednesday · 1 case" });
  assert.equal(nextArguments(cases, "2027-01-21").value, "Not set");
  assert.deepEqual(nextArguments([], "2027-07-15"), { set: 0, label: "Arguments resume", value: "Oct 4, 2027", sub: "Monday · OT2027 opens" });
  assert.equal(nextArguments([], "2028-10-02").value, "Oct 2, 2028");
  assert.equal(nextArguments([], "2028-10-03").value, "Not set");
});
