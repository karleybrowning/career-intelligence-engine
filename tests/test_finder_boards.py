"""Tests for the job-finder adapters added for big-tech search sites and more startup boards.
Synthetic, made-up responses only. Nothing here touches the network."""

import json

import pytest

from career_engine import db, finder

TODAY = "2026-12-10"

TARGETS = {**finder.DEFAULT_TARGETS, "max_age_days": None, "search_terms": ["thermal"], "max_per_term": 60}


def run(conn, companies, net):
    t = {**TARGETS, "companies": companies}
    return finder.fetch_jobs(conn, t, pause=0, log=lambda *_: None, net=net)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(db.init_db(tmp_path / "career.db"))
    yield c
    c.close()


class FakeNet(finder.Net):
    """Answers from canned responses and records every request."""

    def __init__(self, gets=None, posts=None, texts=None, headers=None):
        self.log = []

        def look(table, url, call=True):
            for key, val in (table or {}).items():
                if key in url:
                    return val(url) if callable(val) and call else val
            raise AssertionError(f"unexpected request {url}")

        def g(url):
            self.log.append(("GET", url))
            return look(gets, url)

        def p(url, body, hdrs=None):
            self.log.append(("POST", url, body, hdrs))
            val = look(posts, url, call=False)
            return val(body) if callable(val) else val

        def t(url):
            self.log.append(("GET", url))
            return look(texts, url)

        def h(url, name):
            self.log.append(("GET", url))
            return look(headers, url)

        super().__init__(get_json=g, post_json=p, get_text=t, get_header=h, gap=0)


# ------------------------------------------------------------------ workday

WD_LIST = {"total": 3, "jobPostings": [
    {"title": "Thermal Design Engineer", "externalPath": "/job/US-CA-Santa-Clara/Thermal-Design-Engineer_JR1",
     "locationsText": "US, CA, Santa Clara", "postedOn": "Posted 3 Days Ago"},
    {"title": "Senior Thermal Architect", "externalPath": "/job/x/Senior-Thermal-Architect_JR2",
     "locationsText": "3 Locations", "postedOn": "Posted Today"},
    {"title": "Thermal Engineer", "externalPath": "/job/Israel/Thermal-Engineer_JR3",
     "locationsText": "Israel, Yokneam", "postedOn": "Posted 30+ Days Ago"},
]}


def wd_detail(url):
    if url.endswith("_JR1"):
        return {"jobPostingInfo": {"location": "US, CA, Santa Clara", "startDate": "2026-12-07",
                                   "jobDescription": "<p>Cool <b>GPUs</b></p>"}}
    return {"jobPostingInfo": {"location": "US, TX, Austin", "additionalLocations": ["US, WA, Redmond"],
                               "startDate": "2026-12-10", "jobDescription": "<p>Liquid cooling</p>"}}


def test_workday_search_resolves_multi_location_and_skips_foreign(conn):
    net = FakeNet(posts={"/wday/cxs/acme/Ext/jobs": WD_LIST}, gets={"/wday/cxs/acme/Ext/job/": wd_detail})
    s = run(conn, [{"company": "Acme", "board": "workday", "host": "acme.wd1.myworkdayjobs.com",
                    "tenant": "acme", "site": "Ext"}], net)
    assert (s["scanned"], s["kept"], s["new"]) == (3, 2, 2)
    post = [r for r in net.log if r[0] == "POST"][0]
    assert post[2]["searchText"] == "thermal" and post[2]["limit"] == 20
    assert len([r for r in net.log if r[0] == "GET"]) == 2  # no detail fetch for the Israel posting
    row = conn.execute("SELECT * FROM job_postings WHERE title = 'Senior Thermal Architect'").fetchone()
    assert "Redmond" in row["location"] and row["posted_date"] == "2026-12-10"
    assert row["url"] == "https://acme.wd1.myworkdayjobs.com/en-US/Ext/job/x/Senior-Thermal-Architect_JR2"
    assert row["source"] == "workday" and row["description"] == "Liquid cooling"


def test_workday_paginates_using_first_page_total(conn):
    page = {"jobPostings": [{"title": f"Hardware Validation Engineer {i}", "externalPath": f"/job/p_{i}",
                             "locationsText": "Ohio", "postedOn": "Posted Today"} for i in range(20)]}
    calls = []

    def lister(body):
        calls.append(body["offset"])
        return {**page, "total": 45} if body["offset"] == 0 else {**page, "total": 0}
    net = FakeNet(posts={"/jobs": lister})
    run(conn, [{"company": "Acme", "board": "workday", "host": "a.wd1.myworkdayjobs.com", "tenant": "a",
                "site": "S", "max_per_term": 100}], net)
    assert calls == [0, 20, 40]


def test_workday_date_parsing():
    from datetime import datetime, timezone
    today = datetime(2026, 12, 10, tzinfo=timezone.utc)
    assert finder._workday_date("Posted Today", today) == "2026-12-10"
    assert finder._workday_date("Posted Yesterday", today) == "2026-12-09"
    assert finder._workday_date("Posted 30+ Days Ago", today) == "2026-11-10"
    assert finder._workday_date("", today) is None


def test_post_only_to_listing_searches():
    net = finder.Net(post_json=lambda *a: {}, gap=0)
    with pytest.raises(ValueError):
        net.post_json("https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/Ext/job/x/apply", {})
    with pytest.raises(ValueError):
        finder._request("https://example.com/apply", {"name": "x"})


# ------------------------------------------------------------------ eightfold (Microsoft, Qualcomm)

EF = {"data": {"count": 2, "positions": [
    {"id": 11, "displayJobId": "200", "name": "Thermal Engineer II", "standardizedLocations": ["Redmond, WA, US"],
     "postedTs": 1796947200, "positionUrl": "/careers/job/11", "workLocationOption": "onsite"},
    {"id": 12, "name": "Thermal Engineer", "standardizedLocations": ["Austin, TX, US"], "postedTs": 1796947200,
     "positionUrl": "/careers/job/12", "workLocationOption": "onsite"},
]}}


def test_eightfold_search_and_detail(conn):
    net = FakeNet(gets={"/api/pcsx/search": EF,
                        "/api/pcsx/position_details": {"data": {"jobDescription": "<p>Vapor chambers</p>"}}})
    s = run(conn, [{"company": "Bigco", "board": "eightfold", "host": "careers.big.co", "domain": "big.co",
                    "location_queries": ["Redmond, WA"]}], net)
    assert (s["scanned"], s["kept"]) == (2, 1)
    assert "location=Redmond%2C+WA" in net.log[0][1]
    row = conn.execute("SELECT * FROM job_postings").fetchone()
    assert row["url"] == "https://careers.big.co/careers/job/11" and row["description"] == "Vapor chambers"
    assert row["posted_date"] == "2026-12-11"


# ------------------------------------------------------------------ amazon

def test_amazon_search(conn):
    data = {"hits": 2, "jobs": [
        {"id_icims": "1", "title": "Thermal Engineer, Devices", "job_path": "/en/jobs/1/thermal",
         "normalized_location": "Sunnyvale, California, USA", "posted_date": "December 3, 2026",
         "description": "Design heat sinks", "basic_qualifications": "BS ME"},
        {"id_icims": "2", "title": "Thermal Engineer", "job_path": "/en/jobs/2/thermal",
         "normalized_location": "Austin, Texas, USA", "posted_date": "December 3, 2026"}]}
    net = FakeNet(gets={"amazon.jobs/en/search.json": data})
    s = run(conn, [{"company": "Amazon", "board": "amazon"}], net)
    assert (s["scanned"], s["kept"]) == (2, 1)
    assert "normalized_country_code%5B%5D=USA" in net.log[0][1]
    row = conn.execute("SELECT * FROM job_postings").fetchone()
    assert row["url"] == "https://www.amazon.jobs/en/jobs/1/thermal" and row["posted_date"] == "2026-12-03"
    assert "BS ME" in row["description"]


# ------------------------------------------------------------------ apple

def test_apple_uses_csrf_token_and_search(conn):
    res = {"res": {"totalRecords": 1, "searchResults": [
        {"positionId": "200111", "postingTitle": "Thermal Validation Engineer",
         "transformedPostingTitle": "thermal-validation-engineer", "postDateInGMT": "2026-12-01T10:00:00Z",
         "locations": [{"name": "Santa Clara Valley (Cupertino)"}], "jobSummary": "Thermal tests", "homeOffice": False}]}}
    net = FakeNet(headers={"CSRFToken": "tok123"}, posts={"jobs.apple.com/api/v1/search": res})
    s = run(conn, [{"company": "Apple", "board": "apple"}], net)
    assert s["kept"] == 1
    post = [r for r in net.log if r[0] == "POST"][0]
    assert post[3]["x-apple-csrf-token"] == "tok123" and post[2]["query"] == "thermal"
    row = conn.execute("SELECT * FROM job_postings").fetchone()
    assert row["url"] == "https://jobs.apple.com/en-us/details/200111/thermal-validation-engineer"


# ------------------------------------------------------------------ google

def google_page(rows, total):
    payload = json.dumps([rows, None, total, 20])
    return ("<html><script>AF_initDataCallback({key: 'ds:0', hash: '1', data:[1], sideChannel: {}});"
            f"AF_initDataCallback({{key: 'ds:1', hash: '2', data:{payload}, sideChannel: {{}}}});</html>")


def test_google_parses_embedded_results(conn):
    job = ["123", "Thermal Engineer, Data Center", "https://x/signin", [None, "<ul><li>Cool TPUs</li></ul>"],
           [None, "<p>BS ME</p>"], "proj", None, "Google", "en-US",
           [["Sunnyvale, CA, USA", ["addr"], "Sunnyvale", "94089", "CA", "US"]], [None, "<p>About</p>"],
           [4], [1796947200, 0]]
    net = FakeNet(texts={"careers/applications/jobs/results": google_page([job], 1)})
    s = run(conn, [{"company": "Google", "board": "google"}], net)
    assert s["kept"] == 1
    row = conn.execute("SELECT * FROM job_postings").fetchone()
    assert row["url"].endswith("/jobs/results/123-thermal-engineer-data-center")
    assert row["location"] == "Sunnyvale, CA, USA" and "Cool TPUs" in row["description"]


def test_google_page_without_results():
    assert finder.parse_google("<html>nothing</html>") == ([], 0)


# ------------------------------------------------------------------ jibe (AMD)

def test_jibe_search(conn):
    data = {"totalCount": 2, "jobs": [
        {"data": {"req_id": "1", "slug": "1", "title": "Thermal Design & Validation Engineer", "city": "Santa Clara",
                  "state": "California", "country": "United States", "posted_date": "2026-12-01T00:00:00+0000",
                  "description": "<p>Liquid cooling</p>"}},
        {"data": {"req_id": "2", "slug": "2", "title": "Thermal Engineer", "city": "Austin", "state": "Texas",
                  "country": "United States", "posted_date": "2026-12-01T00:00:00+0000"}}]}
    net = FakeNet(gets={"/api/jobs?": data})
    s = run(conn, [{"company": "AMD", "board": "jibe", "host": "careers.chips.co"}], net)
    assert (s["scanned"], s["kept"]) == (2, 1)
    row = conn.execute("SELECT * FROM job_postings").fetchone()
    assert row["url"] == "https://careers.chips.co/careers-home/jobs/1" and row["description"] == "Liquid cooling"


# ------------------------------------------------------------------ gem and rippling feeds

def test_gem_and_rippling_feeds(conn):
    gem = [{"id": "g1", "title": "Hardware Reliability Engineer", "absolute_url": "https://jobs.gem.com/x/g1",
            "location": {"name": "Palo Alto, CA"}, "first_published_at": "2026-12-02T00:00:00Z",
            "content_plain": "HALT"}]
    rip = [{"uuid": "r1", "name": "Power Validation Engineer", "url": "https://ats.rippling.com/x/jobs/r1",
            "workLocation": {"label": "Remote (United States)"}},
           {"uuid": "r2", "name": "Software Engineer", "url": "https://ats.rippling.com/x/jobs/r2",
            "workLocation": {"label": "Remote (United States)"}}]
    net = FakeNet(gets={"api.gem.com/job_board/v0/x/": gem, "api.rippling.com": rip})
    s = run(conn, [{"company": "G", "board": "gem", "token": "x"}, {"company": "R", "board": "rippling", "token": "x"}], net)
    assert (s["scanned"], s["kept"], s["new"]) == (3, 2, 2)


def test_stand_in_fetch_never_reaches_network_for_search_sites(conn):
    t = {**TARGETS, "companies": [{"company": "Apple", "board": "apple"}]}
    s = finder.fetch_jobs(conn, t, fetch=lambda url: {}, pause=0, log=lambda *_: None)
    assert "network disabled" in s["errors"][0]["error"]


def test_new_title_keywords():
    t = finder.DEFAULT_TARGETS
    assert finder.title_ok("Thermomechanical Engineer", t) and finder.title_ok("Post-Silicon Bring-up Engineer", t)
    assert finder.title_ok("Datacenter Quality Engineer", t) and finder.title_ok("Robotics Integration Lead", t)
    assert not finder.title_ok("Senior Software Engineer, Hardware Tools", t)
    assert not finder.title_ok("Hardware Sales Director", t)



# ------------------------------------------------------------------ smartrecruiters

def test_smartrecruiters_pages_and_detail(conn):
    lst = {"totalFound": 2, "content": [
        {"id": "7", "name": "Thermal Engineer", "releasedDate": "2026-12-01T00:00:00Z",
         "location": {"city": "San Jose", "region": "CA", "country": "us", "fullLocation": "San Jose, CA, United States"}},
        {"id": "8", "name": "Thermal Engineer", "releasedDate": "2026-12-01T00:00:00Z",
         "location": {"fullLocation": "Shenzhen, China"}}]}
    det = {"jobAd": {"sections": {"jobDescription": {"text": "<p>Drive cooling</p>"}}}}
    net = FakeNet(gets={"/postings?": lst, "/postings/7": det})
    s = run(conn, [{"company": "WD", "board": "smartrecruiters", "token": "Acme"}], net)
    assert (s["scanned"], s["kept"]) == (2, 1)
    row = conn.execute("SELECT * FROM job_postings").fetchone()
    assert row["url"] == "https://jobs.smartrecruiters.com/Acme/7" and row["description"] == "Drive cooling"


# ------------------------------------------------------------------ workable and recruitee

def test_workable_and_recruitee(conn):
    wk = {"jobs": [{"shortcode": "AB1", "title": "Robotics Test Engineer", "city": "Oakland", "state": "CA",
                    "country": "US", "url": "https://apply.workable.com/x/j/AB1/", "published_on": "2026-12-01"}]}
    rc = {"offers": [{"id": 5, "title": "Mechanical Engineer", "location": "Remote", "remote": True,
                      "careers_url": "https://x.recruitee.com/o/me", "published_at": "2026-12-02 10:00:00 UTC",
                      "description": "<p>Enclosures</p>"}]}
    net = FakeNet(gets={"apply.workable.com/api/v1/widget/accounts/x": wk, "x.recruitee.com/api/offers": rc})
    s = run(conn, [{"company": "W", "board": "workable", "token": "x"}, {"company": "R", "board": "recruitee", "token": "x"}], net)
    assert (s["scanned"], s["kept"]) == (2, 2)


# ------------------------------------------------------------------ jobvite and icims (HTML lists)

JOBVITE = """<table class="jv-job-list"><tr><td class="jv-job-list-name"><a href="/acme/job/oAb12">Hardware
 Validation Engineer</a></td><td class="jv-job-list-location">San Jose, California</td></tr>
<tr><td class="jv-job-list-name"><a href="/acme/job/oZ9">Accountant</a></td><td class="jv-job-list-location">Remote</td></tr></table>"""

ICIMS = """<ul><li class="iCIMS_JobCardItem"><div class="row"><div class="col-xs-6 header left">
<span class="sr-only field-label">Job Locations</span> <span > US-CA-San Carlos</span></div>
<div class="col-xs-12 title"><a href="https://careers-x.icims.com/jobs/5284/battery-test-systems-engineer/job?in_iframe=1" class="iCIMS_Anchor" title="5284">
<span class="sr-only field-label">Title</span> <h3 > Battery Test Systems Engineer</h3></a></div>
<div class="col-xs-12 description"> Own test equipment.</div></div></li></ul>"""


def test_jobvite_html(conn):
    net = FakeNet(texts={"jobs.jobvite.com/acme/jobs": JOBVITE})
    s = run(conn, [{"company": "J", "board": "jobvite", "token": "acme"}], net)
    assert (s["scanned"], s["kept"]) == (2, 1)
    assert conn.execute("SELECT url FROM job_postings").fetchone()[0] == "https://jobs.jobvite.com/acme/job/oAb12"


def test_icims_html_and_stops_when_nothing_new(conn):
    net = FakeNet(texts={"careers-x.icims.com/jobs/search": ICIMS})
    s = run(conn, [{"company": "I", "board": "icims", "host": "careers-x.icims.com"}], net)
    assert (s["scanned"], s["kept"]) == (1, 1)
    assert len(net.log) == 2  # page 0 had a posting, page 1 had nothing new, so it stopped
    row = conn.execute("SELECT * FROM job_postings").fetchone()
    assert row["title"] == "Battery Test Systems Engineer" and row["location"] == "US-CA-San Carlos"
    assert row["url"] == "https://careers-x.icims.com/jobs/5284/battery-test-systems-engineer/job"


# ------------------------------------------------------------------ YC public job pages

def test_ycombinator_pages(conn):
    import html as _html
    props = {"props": {"jobPostings": [
        {"id": 1, "title": "Mechanical Engineer", "url": "/companies/botco/jobs/1", "location": "San Francisco, CA, US",
         "companyName": "Botco", "companyBatchName": "W25", "companyOneLiner": "Robot arms"},
        {"id": 2, "title": "Staff Software Engineer", "url": "/companies/z/jobs/2", "location": "San Francisco, CA, US",
         "companyName": "Z", "companyBatchName": "S21"}]}}
    page = '<div data-page="' + _html.escape(json.dumps(props)) + '"></div>'
    net = FakeNet(texts={"ycombinator.com": page})
    s = run(conn, [{"company": "YC", "board": "ycombinator", "pages": ["/jobs"]}], net)
    assert (s["scanned"], s["kept"]) == (2, 1)
    row = conn.execute("SELECT * FROM job_postings").fetchone()
    assert row["company"] == "Botco (YC W25)" and row["url"] == "https://www.ycombinator.com/companies/botco/jobs/1"


# ------------------------------------------------------------------ HN Who's Hiring

def test_hn_whos_hiring_keeps_hardware_comments_in_her_locations(conn):
    stories = {"hits": [{"title": "Ask HN: Who wants to be hired? (December 2026)", "objectID": "1"},
                        {"title": "Ask HN: Who is hiring? (December 2026)", "objectID": "2"}]}
    thread = {"children": [
        {"id": 101, "created_at": "2026-12-01T17:00:00Z",
         "text": "Botco | Thermal Engineer | San Francisco, CA | Onsite<p>We build robot arms."},
        {"id": 102, "created_at": "2026-12-01T17:00:00Z", "text": "Webco | Senior Software Engineer | Remote<p>React."},
        {"id": 103, "created_at": "2026-12-01T17:00:00Z", "text": "Chipco | Silicon Validation | Austin, TX<p>Onsite."}]}
    net = FakeNet(gets={"search_by_date": stories, "/items/2": thread})
    s = run(conn, [{"company": "HN", "board": "hackernews"}], net)
    assert (s["scanned"], s["kept"]) == (3, 1)
    row = conn.execute("SELECT * FROM job_postings").fetchone()
    assert row["url"] == "https://news.ycombinator.com/item?id=101" and row["company"] == "HN: Botco"
    assert row["location"] == "San Francisco, CA"
