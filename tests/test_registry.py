"""Keeping track of a case as its id changes: pending, forecast, decided, scored.

Each test is something that went wrong for real, or the rule that prevents it.
"""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from models import predict, score, yearly
from pipeline import dockets, download, interim, oral_args, questions, syllabus, timing, validate

ROOT = Path(__file__).resolve().parent.parent


def entry(date, text):
    return {"Date": date, "Text": text}


class Registry(unittest.TestCase):
    """A small dataset in a temporary folder."""

    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory())) / "data"
        for target, name, value in ((dockets, "DATA", self.data), (interim, "DATA", self.data), (validate, "DATA", self.data),
                                    (oral_args, "DATA", self.data), (oral_args, "ORAL", self.data / "oral"), (yearly, "DATA", self.data), (questions, "DATA", self.data),
                                    (score, "FORECASTS", self.data / "forecasts"), (predict, "FORECASTS", self.data / "forecasts")):
            self.enterContext(mock.patch.object(target, name, value))
        for f in (dockets.decided_cases, dockets.closed_cases):
            self.enterContext(mock.patch.object(f, "__defaults__", (self.data,)))
        (self.data / "forecasts").mkdir(parents=True)
        (self.data / "cases").mkdir()

    def write(self, path, content):
        path = self.data / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(content, sort_keys=False))
        return path

    def decided(self, cid, docket, date, winner="petitioner"):
        self.write(f"cases/{cid[:4]}/{cid}.yaml", {"id": cid, "docket": docket, "dates": {"decided": date}, "decision": {"winning_party": winner}})

    def pending(self, cid, docket, **dates):
        case = {"id": cid, "name": "A v. B", "term": int(cid[:4]), "docket": docket, "dates": dates}
        self.write(f"docket/{cid[:4]}/{cid}.yaml", case)
        return case

    def forecast(self, cid, generated, p=0.7, stage="", **more):
        return self.write(f"forecasts/{cid[:4]}/{stage}/{cid}.yaml", {
            "id": cid, "name": "A v. B", "term": int(cid[:4]), "generated": generated, "prediction": {"p_reverse": p}, "votes": [], **more})

    def quietly(self, f, *args, **kwargs):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = f(*args, **kwargs)
        self.said = out.getvalue()
        return result

    # -- the docket number is the case

    def test_a_docket_number_survives_every_id(self):
        self.assertEqual([dockets.slug_of_id(i) for i in ("2026-d25-459", "2025-d25a312", "2025-037", "")], ["25-459", "25a312", None, None])
        self.decided("2025-032", "24-43", "2026-06-30")
        self.decided("2019-001", "18-1", "2019-11-01")
        self.write("consolidations.yaml", {2025: {"24-38": "2025-d24-43", "9-9": "2025-d1-1"}})
        for first in (2020, 2025):  # the first term asked for is included
            found = dockets.decided_cases(first)
            self.assertEqual({k: v["id"] for k, v in found.items()}, {"24-43": "2025-032", "24-38": "2025-032"})

    def test_a_reused_docket_number_is_not_the_same_case(self):
        def oyez(name, *decided):
            return {"name": name, "timeline": [None, {"event": "Argued", "dates": [0]}, {"event": "Decided", "dates": [interim.datetime.datetime.fromisoformat(
                d + "T12:00:00+00:00").timestamp() for d in decided]}]}
        for theirs, ours, decided, same in (
                (oyez("Gibson v. Florida Legislative Investigation Committee", "1963-03-25"), "BAKER et al. v. CARR et al.", "1962-03-26", False),
                (oyez("Bartkus v. Illinois", "1958-01-06", "1959-03-30"), "COOPER et al., MEMBERS OF THE BOARD OF DIRECTORS v. AARON et al.", "1958-09-12", False),
                (oyez("Baker v. Carr", "1962-03-26"), "BAKER et al. v. CARR et al.", "1962-03-26", True),
                (oyez("Robinson v. United States", "1995-12-06"), "ROLAND J. BAILEY v. UNITED STATES", "1995-12-06", True),  # its companion
                (oyez("U.S. Department of Transportation v. Association of American Railroads", "2015-03-09"), "DOT v. ASS'N OF AM. R.R.", "2015-03-09", True),
                (oyez("Trump v. Slaughter", "2026-07-29"), "TRUMP v. SLAUGHTER", "2026-06-29", True),  # a date typo at Oyez
                ({"name": "Apple v. Epic Games"}, "Apple Inc. v. Epic Games, Inc.", None, True)):
            self.assertEqual(dockets.same_case(theirs, ours, decided), same, ours)

    def test_question_text_loses_its_markup_and_nothing_else(self):
        for raw, text in (("<p>May a judge review it <em>in camera</em>?</p>\n", "May a judge review it in camera?"),
                          ("&lt;p&gt;Does the restraint violate the defendant&rsquo;s rights?&lt;/p&gt;", "Does the restraint violate the defendant’s rights?"),
                          ("<ol><li>First?</li><li>Second?</li></ol>", "First? Second?"), ("Is a share < 5 and > 3 enough?", "Is a share < 5 and > 3 enough?"),
                          ("<p> </p>", None), (None, None)):
            self.assertEqual(interim.strip_html(raw), text)

    def test_an_impossible_grant_date_is_a_typo(self):
        for granted, argued, docket, fine in (("2026-10-18", "2026-01-21", "25A312", False), ("1978-10-13", "1988-02-24", "86-1824", False),
                                              ("2003-06-16", "2010-01-11", "132, Orig.", True), ("2025-10-01", "2026-01-21", "25A312", True)):
            self.assertEqual(timing.possible(granted, {"docket": docket, "dates": {"argued": argued, "decided": "2027-06-29"}}), fine, granted)

    def test_questions_are_replaced_one_term_at_a_time(self):
        text = "Did the lower court err in what it held about {}?"
        self.write("text/questions.yaml", {"questions": {"2024-001": "older", "2025-001": "from before", "2025-009": "a wrong match"}})
        scdb = {(2024, "23-1"): {"id": "2024-001", "name": "A v. B", "decided": "2025-01-01"},
                **{(2025, f"24-{n}"): {"id": f"2025-00{n}", "name": f"{name} v. Ohio", "decided": "2026-01-01"} for n, name in ((1, "Adams"), (2, "Brown"), (3, "Clark"), (9, "Davis"))}}
        stubs = [{"docket_number": f"24-{n}", "name": name, "href": name} for n, name in (
            (1, "Adams v. Ohio"), (2, "Brown v. Ohio"), (3, "Clark v. Ohio"), (8, "Evans v. Ohio"), (9, "Gibson v. Florida"))]
        saved = {"Adams v. Ohio": {"name": "Adams v. Ohio", "question": text.format("Adams")}, "Clark v. Ohio": {"name": "Clark v. Ohio", "question": "TBD"},
                 "Brown v. Ohio": {"name": "Kennedy v. Mendoza-Martinez", "question": text.format("Kennedy")}}  # saved under the same docket number

        def detail(term, stub, refresh):
            if refresh:
                return {"name": stub["name"], "question": text.format("Brown")}
            return saved[stub["href"]]

        def harvest(detail):
            with mock.patch.object(questions, "scdb_cases", lambda: scdb), mock.patch.object(questions, "oyez_term_stubs", lambda term, refresh: stubs), \
                    mock.patch.object(questions, "oyez_detail", detail):
                self.quietly(questions.harvest, 2025, 2025)
            return questions.on_file()
        before = questions.on_file()
        self.assertEqual(harvest(mock.Mock(side_effect=TimeoutError)), before)  # Oyez is down
        self.assertEqual(harvest(detail), {"2024-001": "older", "2025-001": text.format("Adams"), "2025-002": text.format("Brown")})

    # -- the pending docket

    def test_the_courts_docket_says_what_happened_and_when(self):
        events = interim.docket_events({"ProceedingsandOrder": [
            entry("Oct 13 2026", "Petition GRANTED limited to the following question: Whether the appeal was properly dismissed."),
            entry("Sep 04 2026", "SET FOR ARGUMENT on Monday, November 30, 2026."),
            entry("Oct 01 2026", "Motion to dismiss the writ of certiorari as improvidently granted DENIED."),
            entry("Oct 20 2026", "Case dismissed under Rule 46.2 only as to petitioner Cutberto Viramontes."),
            entry("Nov 30 2026", "Argued. For petitioners: Gregory J. Dubinsky, New York, N. Y.")]})
        self.assertEqual(events, {"granted": "2026-10-13", "scheduled": "2026-11-30", "argued": "2026-11-30"})
        self.assertEqual(interim.docket_events({"ProceedingsandOrder": [
            entry("Oct 19 2026", "Application (26A528) to file a consolidated brief in opposition in excess of word limits granted by Justice Sotomayor."),
            entry("Dec 16 2026", "Petition GRANTED.  The petition for a writ of certiorari in No. 26-96 is GRANTED.  The cases are consolidated."),
            entry("Dec 16 2026", "Because the Court has consolidated these cases, future filings and activity in the cases will now be reflected on the docket of No. 26-96.")]}),
            {"granted": "2026-12-16", "lead": "26-96"})
        for text, kind in (("Case Dismissed - Rule 46.", "dismissed"), ("Judgment and Mandate Issued.", "ruled"),
                           ("Writ of certiorari dismissed as improvidently granted. Opinion per curiam.", "dismissed"),
                           ("Petition GRANTED. Judgment REVERSED and case REMANDED. Opinion per curiam.", "ruled"),
                           ("Adjudged to be AFFIRMED. Kagan, J., delivered the opinion of the Court.", "ruled")):
            events = interim.docket_events({"ProceedingsandOrder": [entry("Sep 11 2026", text)]})
            events.pop("granted", None)
            self.assertEqual(events, {kind: "2026-09-11", "how": text[:120]})
        self.assertEqual(interim.docket_events(None), {})

    def ingest(self, listings, court, today="2026-12-22", granted=()):
        """Run the ingest against pretend Oyez listings {term: [docket or (docket, timeline)]} and Court dockets
        (None: the Court's site is down). `granted` is the Court's own list for OT2026."""
        import datetime
        stubs = {t: [{"docket_number": d if isinstance(d, str) else d[0], "href": f"{t}/{d if isinstance(d, str) else d[0]}",
                      "timeline": [] if isinstance(d, str) else d[1]} for d in listing] for t, listing in listings.items()}

        class Now(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromisoformat(today + "T12:00:00").replace(tzinfo=tz)
        with mock.patch.object(interim, "oyez_term_stubs", lambda term, refresh: stubs.get(term, [])), \
                mock.patch.object(interim, "oyez_detail", lambda term, stub, refresh: {"name": "A v. B", **stub}), \
                mock.patch.object(interim, "scotus_docket", lambda d, refresh: None if court is None else {
                    "PetitionerTitle": "A, et al., Petitioners", "RespondentTitle": "B", "LowerCourt": "The Ninth Circuit", "ProceedingsandOrder": court.get(d, [])}), \
                mock.patch.object(interim, "court_list", lambda term, refresh: None if court is None else list(granted) if term == 2026 else []), \
                mock.patch.object(interim, "ingest_decided", lambda term, refresh: None), \
                mock.patch.object(interim, "target_terms", lambda: [2026]), \
                mock.patch.object(interim.datetime, "datetime", Now), mock.patch.object(interim.sys, "argv", ["interim"]):
            self.quietly(interim.main)
        return {p.stem: (yaml.safe_load(p.read_text()).get("dates") or {}) for p in sorted((self.data / "docket").glob("*/*.yaml"))}

    def test_only_cases_still_waiting_are_pending(self):
        self.decided("2025-062", "25-248", "2026-04-20")                # a summary reversal, listed again this term
        self.decided("2025-032", "24-43", "2026-06-30")
        self.write("consolidations.yaml", {2025: {"24-38": "2025-d24-43"}})
        for old in ("2025-d25-83", "2023-d22-1"):                       # left behind by earlier terms
            self.pending(old, old[6:])
        found = self.ingest({2027: ["26-900"], 2026: ["25-248", "25-498", "25-886", "25-183", "24-38", "26-1", "26-900"], 2025: ["25-83", "25-498", "25-77"]},
                            {"25-886": [entry("Aug 04 2026", "SET FOR ARGUMENT on Tuesday, October 13, 2026."), entry("Sep 11 2026", "Case Dismissed - Rule 46.")],
                             "25-83": [entry("Jun 15 2026", "Judgment Issued.")],
                             "25-183": [entry("Sep 04 2026", "SET FOR ARGUMENT on Monday, November 30, 2026."), entry("Nov 30 2026", "Argued. For petitioners: X.")],
                             "26-1": [entry("Nov 02 2026", "SET FOR ARGUMENT on Monday, January 11, 2027.")]})
        self.assertEqual(found, {"2025-d25-77": {}, "2026-d25-183": {"argued": "2026-11-30"}, "2026-d25-498": {},
                                 "2026-d26-1": {"scheduled_argument": "2027-01-11"}, "2027-d26-900": {}})
        self.assertEqual(dockets.closed_cases(), {"25-886": {"id": "2026-d25-886", "name": "A v. B", "ended": "2026-09-11", "how": "Case Dismissed - Rule 46."}})
        self.assertEqual(self.quietly(validate.check_docket), [])

    def test_a_case_oyez_has_not_listed_comes_from_the_court(self):
        self.decided("2026-d25-459", "25-459", "2026-12-09")
        court = {"26-96": [entry("Dec 16 2026", "Petition GRANTED."), entry("Dec 16 2026", "Future filings will now be reflected on the docket of No. 26-96.")],
                 "26-109": [entry("Dec 16 2026", "Petition GRANTED."), entry("Dec 16 2026", "Future filings will now be reflected on the docket of No. 26-96.")],
                 "25-886": [entry("Jun 15 2026", "Petition GRANTED."), entry("Sep 11 2026", "Case Dismissed - Rule 46.")],
                 "26-12": [entry("Oct 19 2026", "Petition GRANTED."), entry("Dec 04 2026", "SET FOR ARGUMENT on Monday, January 11, 2027.")]}
        granted = ["25-459", "25-886", "26-12", "26-96", "26-109"]
        found = self.ingest({2026: ["26-12"]}, court, granted=granted)
        self.assertEqual(found, {"2026-d26-12": {"granted": "2026-10-19", "scheduled_argument": "2027-01-11"}, "2026-d26-96": {"granted": "2026-12-16"}})
        self.assertEqual(list(dockets.closed_cases()), ["25-886"])
        record = yaml.safe_load((self.data / "docket/2026/2026-d26-96.yaml").read_text())
        self.assertEqual({k: record.get(k) for k in ("name", "sources", "lower_court", "parties", "court_url")}, {
            "name": "A v. B", "sources": ["supremecourt.gov"], "lower_court": {"name": "The Ninth Circuit"}, "parties": {"petitioner_name": "A", "respondent_name": "B"},
            "court_url": "https://www.supremecourt.gov/docket/docketfiles/html/public/26-96.html"})
        self.assertEqual(self.ingest({2026: ["26-12"]}, None), found)  # the Court's site is down
        self.ingest({2026: ["26-12", "26-96"]}, court, granted=granted)  # and once Oyez has it, Oyez's record takes over
        self.assertEqual(yaml.safe_load((self.data / "docket/2026/2026-d26-96.yaml").read_text())["sources"], ["oyez"])

    def test_docket_numbers_come_from_the_lists_links(self):
        import zlib
        page = zlib.compress(b"<</URI (https://www.supremecourt.gov/qp/26-00142qp.pdf)>> <</URI(https://www.supremecourt.gov/qp/25-07026qp.pdf)>>")
        pdf = b"%PDF-1.7 /URI (https://www.supremecourt.gov/qp/26-00096qp.pdf)\nstream\r\n" + page + b"\nendstream\nstream\nnot compressed\nendstream"
        with mock.patch.object(interim, "court_file", lambda url, name, refresh: pdf if url.endswith("/26grantednotedlist.pdf") else self.fail(url)):
            self.assertEqual(interim.court_list(2026, True), ["25-7026", "26-96", "26-142"])
        for error, expected in ((interim.HTTPError("", 404, "", None, None), []), (interim.HTTPError("", 503, "", None, None), None), (TimeoutError(), None)):
            with mock.patch.object(interim, "court_file", side_effect=error):
                self.assertEqual(self.quietly(interim.court_list, 2027, True), expected)

    def test_party_names_lose_their_titles(self):
        for title, name in (("Jennifer Davenport, Attorney General of New Jersey, et al., Petitioners", "Jennifer Davenport"), ("United States, Petitioner", "United States"),
                            ("J.R. Simplot Company, LLC, Petitioner", "J.R. Simplot Company, LLC"), ("Eddie Grant, Jr., et al., Petitioners", "Eddie Grant, Jr."),
                            ("Association of New Jersey Rifle and Pistol Clubs, Inc., et al.", "Association of New Jersey Rifle and Pistol Clubs, Inc."),
                            ("Horseracing Integrity and Safety Authority, Incorporated, et al., Petitioners", "Horseracing Integrity and Safety Authority, Incorporated"), (None, "")):
            self.assertEqual(interim.party(title), name)

    def test_nothing_changes_while_the_courts_site_is_down(self):
        listings = {2026: ["25-886", "25-183", "26-1", "26-2"]}
        found = self.ingest(listings, {"25-886": [entry("Sep 11 2026", "Case Dismissed - Rule 46.")], "25-183": [entry("Nov 30 2026", "Argued. For petitioners: X.")],
                                       "26-1": [entry("Nov 02 2026", "SET FOR ARGUMENT on Monday, January 11, 2027.")]})
        self.assertEqual(found, {"2026-d25-183": {"argued": "2026-11-30"}, "2026-d26-1": {"scheduled_argument": "2027-01-11"}, "2026-d26-2": {}})
        self.assertEqual(self.ingest(listings, None), found)
        self.assertEqual(list(dockets.closed_cases()), ["25-886"])

    def test_argument_data_outlasts_an_oyez_outage(self):
        def counts(n):
            return {"sessions": 1, "justices": {"EKagan": {"tp": n, "wp": n, "tr": 0, "wr": 0}}}

        def harvest(answers):
            with mock.patch.object(oral_args, "fetch_json", lambda url, name, budget, fresh=False: answers.get(name)), \
                    mock.patch.object(oral_args, "case_features", lambda detail, *a: counts(detail["n"]) if detail["n"] else None), \
                    mock.patch.object(oral_args, "justice_matcher", lambda: None):
                self.quietly(oral_args.harvest_term, 2025, 100, fresh=True)
            return {cid: (c["docket"], c["justices"]["EKagan"]["tp"]) for cid, c in yaml.safe_load(path.read_text())["cases"].items()}
        for cid, docket in (("2025-020", "24-1"), ("2025-021", "24-2"), ("2025-022", "24-3"), ("2025-023", "24-4")):
            self.write(f"cases/2025/{cid}.yaml", {"id": cid, "name": f"Party {docket[-1]} v. Ohio", "docket": docket, "dates": {"argued": "2025-11-04", "decided": "2026-01-20"}})
        path = self.write("oral/2025.yaml", {"term": 2025, "cases": {"2025-d24-1": {"docket": "24-1", **counts(1)}, "2025-d24-2": {"docket": "24-2", **counts(2)}}})
        self.assertEqual(harvest({}), {"2025-d24-1": ("24-1", 1), "2025-d24-2": ("24-2", 2)})
        listing = [{"docket_number": d, "href": d, "name": f"Party {d[-1]} v. Ohio"} for d in ("24-1", "24-2", "24-3")] + [
            {"docket_number": "24-4", "href": "x", "name": "Gibson v. Florida"}]  # another case with the same number
        self.assertEqual(harvest({"term-2025": listing, "case-2025-24-2": {"n": 5}, "case-2025-24-3": {"n": 0}, "case-2025-24-4": {"n": 7}}),  # one answers, one has no transcript yet
                         {"2025-020": ("24-1", 1), "2025-021": ("24-2", 5)})

    def test_a_new_scdb_term_is_caught_up_once(self):
        did = []

        def catch_up():
            did.clear()
            self.quietly(yearly.main)
            return list(did)
        for module, name, result in ((yearly.oral_args, "harvest_term", None), (yearly.timing, "main", None), (yearly.features, "build", "votes"),
                                     (yearly.questions, "harvest", None), (yearly.ideal_points, "fit", ("scores", 0, 0)), (yearly.ideal_points, "write_scores", None),
                                     (yearly.ideal_points, "face_checks", None), (yearly.ideal_points, "bootstrap", "errors"), (yearly.ideal_points, "write_se", None)):
            self.enterContext(mock.patch.object(module, name, lambda *a, _name=name, _result=result, **k: did.append((_name, a[0] if a else None)) or _result))
        arguments, asked, refit = [("harvest_term", 2025), ("main", [2025])], [("harvest", 2025)], [
            ("build", None), ("fit", "votes"), ("write_scores", "scores"), ("face_checks", "scores"), ("bootstrap", "votes"), ("write_se", "errors")]
        self.write("meta.yaml", {"counts": {"last_term": 2025}})
        self.write("scores/ideal-points.yaml", {"justices": {"EKagan": {2023: -0.7, 2024: -0.8}, "SGBreyer": {2021: -0.5}}})
        self.decided("2025-020", "24-1", "2026-01-20")
        self.pending("2025-d24-2", "24-2", argued="2026-04-20")
        self.write("oral/2025.yaml", {"cases": {"2025-d24-1": {}, "2025-d24-2": {}}})  # ids from before the release
        self.write("timing/2025.yaml", {})
        self.write("text/questions.yaml", {"questions": {"2024-001": "Whether..."}})
        self.assertEqual(catch_up(), arguments + asked + refit)
        self.write("text/questions.yaml", {"questions": {"2024-001": "Whether...", "2025-020": "Whether..."}})
        self.write("oral/2025.yaml", {"cases": {"2025-020": {}, "2025-d24-2": {}}})  # one still pending
        self.assertEqual(catch_up(), refit)
        self.write("scores/ideal-points.yaml", {"justices": {"EKagan": {2024: -0.8, 2025: -0.8}, "SGBreyer": {2021: -0.5}}})
        self.assertEqual(catch_up(), [])
        (self.data / "timing/2025.yaml").unlink()
        self.assertEqual(catch_up(), arguments)

    def test_the_validator_notices_a_case_that_should_not_be_pending(self):
        self.decided("2025-037", "25A312", "2026-06-29")
        self.pending("2025-d25a312", "25A312")
        self.pending("2025-d25-498", "25-498")
        self.pending("2026-d25-498", "25-498")
        self.forecast("2025-d25-498", "2026-10-05T21:14:00Z")
        self.forecast("2026-d25-498", "2026-11-09T22:57:28Z")
        problems = " ".join(self.quietly(validate.check_docket))
        for words in ("decided as 2025-037", "also pending as 2025-d25-498", "also has a forecast as 2025-d25-498"):
            self.assertIn(words, problems)

    # -- forecasts

    def test_a_forecast_and_its_coding_follow_a_case_into_a_new_term(self):
        self.forecast("2025-d25-498", "2026-10-05T21:14:00Z", p=0.658)
        self.forecast("2025-d25-498", "2026-10-06T21:14:00Z", p=0.314, stage="post-argument")
        case = self.pending("2026-d25-498", "25-498", argued="2026-10-06")
        self.assertEqual(predict.codes_for([case], {"2025-d25-498": {"issue_area": 8}, "2025-d25-1": {}}), {"2026-d25-498": {"issue_area": 8}})
        self.quietly(predict.carry_over, [case])
        moved = yaml.safe_load((self.data / "forecasts/2026/2026-d25-498.yaml").read_text())
        self.assertEqual({k: moved[k] for k in ("id", "term", "registered_as", "generated", "prediction")},
                         {"id": "2026-d25-498", "term": 2026, "registered_as": "2025-d25-498", "generated": "2026-10-05T21:14:00Z", "prediction": {"p_reverse": 0.658}})
        self.assertTrue((self.data / "forecasts/2026/post-argument/2026-d25-498.yaml").exists())
        self.assertEqual(list((self.data / "forecasts/2025").rglob("*.yaml")), [])
        self.quietly(predict.carry_over, [case])  # and only once
        self.assertEqual(self.said, "")

    def test_a_forecast_keeps_its_date_until_it_changes(self):
        path = self.forecast("2026-d26-1", "2026-11-24T00:41:31Z", registered_as="2025-d26-1")
        same = {**yaml.safe_load(path.read_text()), "generated": "2026-12-01T03:42:02Z"}
        del same["registered_as"]
        self.assertFalse(predict.write_forecast(path, same))
        self.assertIn("2026-11-24", path.read_text())
        self.assertTrue(predict.write_forecast(path, {**same, "prediction": {"p_reverse": 0.71}}))
        self.assertIn("2026-12-01", path.read_text())
        self.assertIn("registered_as: 2025-d26-1", path.read_text())
        self.assertTrue(predict.write_forecast(path.with_name("2026-d26-2.yaml"), same))

    def test_forecasts_freeze_on_argument_day_without_waiting_for_oyez(self):
        path = self.forecast("2026-d25-183", "2026-11-24T00:41:31Z")
        for dates, frozen in (({"scheduled_argument": "2026-11-30"}, True), ({"argued": "2026-11-30"}, True),
                              ({"scheduled_argument": "2026-12-01"}, False), ({"granted": "2026-06-01"}, False), ({}, False)):
            self.assertEqual(predict.frozen_at_argument({"dates": dates}, path, "2026-11-30"), frozen, dates)
        self.assertFalse(predict.frozen_at_argument({"dates": {"argued": "2026-11-30"}}, path.with_name("none.yaml"), "2026-12-08"))

    def test_each_case_is_forecast_with_the_votes_before_its_own_term(self):
        cases = [{"id": "b", "term": 2026}, {"id": "a", "term": 2025}, {"id": "c", "term": 2026}]
        self.assertEqual([(t, [c["id"] for c in group]) for t, group in predict.by_term(cases)], [(2025, ["a"]), (2026, ["b", "c"])])

    def test_only_the_united_states_is_the_united_states(self):
        for name, expected in (("United States", True), ("United States of America, et al.", True), ("United States Congress", False),
                               ("United States District Court for the District of Columbia", False), ("Department of Justice", False), (None, False)):
            self.assertEqual(predict.is_united_states(name), expected, name)

    # -- scoring

    def test_results_are_found_under_any_id(self):
        self.decided("2026-014", "25-459", "2026-12-09")
        self.decided("2025-032", "24-43", "2026-06-30")
        self.write("consolidations.yaml", {2025: {"24-38": "2025-d24-43"}})
        self.write("docket/closed.yaml", {"25-886": {"id": "2026-d25-886", "name": "Genalo v. Black", "ended": "2026-09-11", "how": "Case Dismissed - Rule 46."}})
        self.forecast("2026-d25-459", "2026-11-09T22:57:28Z", p=0.675)
        self.forecast("2025-d24-38", "2026-07-04T05:50:24Z")
        self.forecast("2026-d25-886", "2026-09-07T00:00:00Z")
        self.forecast("2026-d26-1", "2026-12-21T00:00:00Z")
        scored, left_out, waiting = self.quietly(score.collect)
        self.assertEqual([(s["id"], s["decided_as"], s["hit"], s["p_reverse"]) for s in scored], [("2026-d25-459", "2026-014", True, 0.675)])
        self.assertEqual({e["id"]: e["reason"] for e in left_out}, {
            "2025-d24-38": "decided 2026-06-30 but forecast registered 2026-07-04 — not ex-ante",
            "2026-d25-886": "ended 2026-09-11 without a ruling (Case Dismissed - Rule 46)"})
        self.assertEqual(waiting, 1)

    def test_nothing_written_on_decision_day_counts(self):
        self.decided("2026-d25-1", "25-1", "2026-12-09")
        for generated, counts in (("2026-12-09T04:59:00Z", True), ("2026-12-09T05:01:00Z", False), ("2026-12-09T21:36:00Z", False)):  # midnight in Washington
            self.forecast("2026-d25-1", generated)
            self.assertEqual(len(self.quietly(score.collect)[0]), counts, generated)

    def test_two_forecasts_for_one_case_count_once(self):
        self.decided("2026-d25-459", "25-459", "2026-12-09")
        self.forecast("2025-d25-459", "2026-10-05T21:14:00Z", p=0.693)
        self.forecast("2026-d25-459", "2026-11-09T22:57:28Z", p=0.675)
        self.assertEqual([s["p_reverse"] for s in self.quietly(score.collect)[0]], [0.675])
        self.assertIn("two forecasts", self.said)


class Votes(unittest.TestCase):
    """Wording from real opinions."""

    def against(self, text):
        votes, author, unsigned = syllabus.parse_lineup(text)
        full = syllabus.complete_votes(votes, author, unsigned)
        self.assertEqual(len(full), 9)
        return sorted(j for j, v in full.items() if v.get("in_majority") is False), unsigned

    def test_unsigned_rulings_count_the_dissents_they_note(self):
        for text, expected in (
                ("It is so ordered. Justice Sotomayor and Justice Jackson would deny the applications.", ["KBJackson", "SSotomayor"]),
                ("JUSTICE SOTOMAYOR, with whom JUSTICE KAGAN and\nJUSTICE JACKSON join, dissenting.", ["EKagan", "KBJackson", "SSotomayor"]),
                ("JUSTICE ALITO, with whom JUSTICE THOMAS joins, and with whom THE CHIEF JUSTICE and JUSTICE GORSUCH join as to Parts I, III, and IV, dissenting.",
                 ["CThomas", "JGRoberts", "NMGorsuch", "SAAlito"]),
                ("Biden v. Nebraska, 600 U. S. 477, 508 (2023) (Barrett, J., concurring). JUSTICE BARRETT, concurring. It is so ordered.", [])):
            self.assertEqual(self.against("Per Curiam. " + text), (expected, True), text)

    def test_a_page_header_in_the_middle_of_the_votes(self):
        self.assertEqual(self.against(
            "ROBERTS, C. J., delivered the opinion of the Court, in which SOTOMAYOR, KAGAN, KAVANAUGH, and JACKSON, JJ., joined. THOMAS, J., filed a\n\n"
            "6\n\nTRUMP v. COOK\nSyllabus\n\ndissenting opinion. ALITO, J., filed a dissenting opinion, in which GORSUCH, J., joined. BARRETT, J., filed\n"
            "Cite as: 609 U. S. ____ (2026)\n\n7\n\nSyllabus\n\na dissenting opinion."), (["ACBarrett", "CThomas", "NMGorsuch", "SAAlito"], False))


class Download(unittest.TestCase):
    def setUp(self):
        self.sources = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(download, "SOURCES", self.sources))
        self.enterContext(mock.patch.object(download.time, "sleep", lambda s: None))
        self.enterContext(mock.patch.object(download, "urlopen", side_effect=OSError("timed out")))

    def test_an_outage_keeps_the_release_on_file(self):
        (self.sources / "a.csv").write_text("x")
        manifest = yaml.safe_dump({"modern_release": "2026_01", "legacy_release": "Legacy_07", "downloaded": "2026-12-21", "files": {"modern_case": "a.csv"}})
        (self.sources / "manifest.yaml").write_text(manifest)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            download.main()
        self.assertIn("keeping release 2026_01", out.getvalue())
        self.assertEqual((self.sources / "manifest.yaml").read_text(), manifest)

    def test_an_outage_with_nothing_on_file_stops(self):
        with self.assertRaises(SystemExit):
            download.main()


class Jobs(unittest.TestCase):
    def test_the_scheduled_jobs_parse_and_run_modules_that_exist(self):
        ran = set()
        for path in (ROOT / ".github" / "workflows").glob("*.yml"):
            for job in yaml.safe_load(path.read_text())["jobs"].values():
                for step in job["steps"]:
                    words = step.get("run", "").split()
                    ran |= {b for a, b in zip(words, words[1:]) if a == "-m" and "." in b}
        self.assertGreater(len(ran), 9)
        weekly = (ROOT / ".github" / "workflows" / "refresh.yml").read_text()
        self.assertLess(weekly.index("models.yearly"), weekly.index("models.features"))  # the forecasts learn from what it collects
        for module in ran:
            self.assertTrue((ROOT / (module.replace(".", "/") + ".py")).exists(), module)


if __name__ == "__main__":
    unittest.main()
