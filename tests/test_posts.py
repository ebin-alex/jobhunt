"""Pasted-post parsing. No network, no database."""

from __future__ import annotations

from jobhunt.posts import company_from_domain, parse_post, split_posts

LINKEDIN = """
We are hiring for a Linux System Administrator at Acme Labs!

Role: Linux System Administrator
Experience: 1-3 years
Location: Bengaluru (Hybrid)
Skills: RHEL, Ubuntu, Ansible, Zabbix, Nginx
Share your resume to careers@acmelabs.com
"""

NOC = """
Urgent opening: NOC Engineer
Company: Netops India Pvt Ltd
Freshers welcome, Kochi
Mail hr@netopsindia.com
"""

NO_ADDRESS = """
Looking for a DevOps Engineer in Pune. DM me if interested.
"""


def test_role_field_wins_over_the_phrases():
    job = parse_post(LINKEDIN)
    assert job["title"] == "Linux System Administrator"
    assert job["company"] == "Acme Labs"
    assert job["hr_emails"] == "careers@acmelabs.com"
    assert job["exp_lo"] == 1
    assert job["exp_hi"] == 3


def test_locations_are_read_from_the_body():
    job = parse_post(LINKEDIN)
    assert "Bengaluru" in job["location"]
    assert "Hybrid" in job["location"]


def test_company_field_wins_over_the_domain():
    job = parse_post(NOC)
    assert job["title"] == "NOC Engineer"
    assert job["company"] == "Netops India Pvt Ltd"
    assert job["hr_emails"] == "hr@netopsindia.com"


def test_company_falls_back_to_the_domain():
    job = parse_post("Hiring: Linux Admin. Send resume to careers@bluewave-systems.com")
    assert job["company"] == "Bluewave Systems"


def test_post_without_an_address_is_ignored():
    assert parse_post(NO_ADDRESS) is None


def test_noreply_style_addresses_are_not_usable():
    # `emails.is_usable` rejects role addresses that never accept replies.
    job = parse_post("Hiring: Linux Admin. Apply at noreply@acme.com")
    assert job is None


def test_company_from_domain_strips_mailbox_words():
    assert company_from_domain("hr@acme-labs.com") == "Acme Labs"
    assert company_from_domain("careers@bluewave.co.in") == "Bluewave"
    assert company_from_domain("info@tcs.com") == "TCS"


def test_title_stops_at_the_send_instruction():
    job = parse_post("Graphic Designer needed, send portfolio to design@studio.com")
    assert job["title"] == "Graphic Designer"


def test_source_is_recorded_as_linkedin_when_the_text_mentions_it():
    text = "Role: NOC Engineer\nMail hr@netopsindia.com\nhttps://www.linkedin.com/posts/xyz"
    assert parse_post(text)["source"] == "linkedin-post"
    assert parse_post(NOC)["source"] == "pasted-post"


def test_the_same_post_yields_the_same_fingerprint():
    assert parse_post(NOC)["source_job_id"] == parse_post(NOC)["source_job_id"]


def test_explicit_separators_split_posts():
    text = LINKEDIN + "\n---------------------------------\n" + NOC
    assert len(split_posts(text)) == 2


def test_posts_without_separators_split_on_the_address():
    text = LINKEDIN + "\n\n" + NOC
    blocks = split_posts(text)
    assert len(blocks) == 2
    assert all("@" in b for b in blocks)


def test_every_address_in_a_post_is_kept():
    text = "Role: Linux Admin\nhr@acme.com or careers@acme.com"
    job = parse_post(text)
    assert job["hr_emails"] == "hr@acme.com,careers@acme.com"
