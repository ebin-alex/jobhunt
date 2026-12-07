"""Speculative-lane selection rules. No network, no database."""

from __future__ import annotations

from jobhunt.speculative import DESCRIPTOR, display_name, plausible_address


def test_address_matching_the_company_is_accepted():
    assert plausible_address("simelabs", "hr@simelabs.com")
    assert plausible_address("techversantinfotech", "careers@techversantinfotech.com")
    assert plausible_address("mozilor", "careers@mozilor.com")


def test_prefix_shared_with_the_company_is_accepted():
    # Company key is truncated in the domain, which is common.
    assert plausible_address("ainsurtech", "hr@ainsurtek.com")
    assert plausible_address("penguindatacentre", "careers@penguininc.com")
    assert plausible_address("vipointsolutions", "hr@vipointsolutions.net")


def test_foreign_or_unrelated_domain_is_rejected():
    # Real regressions: a Saudi domain on a Technopark company, and a sister
    # brand's mailbox.
    assert not plausible_address("cseidctechnologies", "jobs@cse.com.sa")
    assert not plausible_address("doothinternetservice", "talent@arilluslabs.com")


def test_short_domain_label_is_rejected():
    assert not plausible_address("acme", "hr@ac.co")
    assert not plausible_address("acme", "hr@x.com")


def test_empty_address_is_rejected():
    assert not plausible_address("acme", "")


def test_display_name_drops_the_tagline():
    assert display_name("Simelabs - An Astek Company") == "Simelabs"
    assert display_name("Planet Media India ( PMIN Agency Pvt.Ltd") == "Planet Media India"


def test_display_name_drops_legal_suffixes():
    assert display_name("Empay Software Solutions Private Limited") == "Empay Software Solutions"
    assert display_name("VIPoint Solutions Pvt Ltd") == "VIPoint Solutions"


def test_display_name_keeps_a_plain_name():
    assert display_name("Mozilor Technologies") == "Mozilor Technologies"
    assert display_name("Tranzmeo") == "Tranzmeo"


def test_descriptor_pattern_only_splits_on_spaced_dashes():
    assert DESCRIPTOR.split("Simelabs - An Astek Company")[0] == "Simelabs"
    assert DESCRIPTOR.split("Tata-Consultancy")[0] == "Tata-Consultancy"
