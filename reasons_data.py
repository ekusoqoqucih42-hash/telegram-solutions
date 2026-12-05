from typing import List, Tuple
from telethon import types


def build_reasons() -> List[Tuple[str, str, object]]:
    """Build report reason keys, display labels, and Telethon InputReportReason instances."""
    return [
        ("dont_like", "I don't like it", types.InputReportReasonOther()),
        ("child_abuse", "Child abuse", types.InputReportReasonChildAbuse()),
        ("violence", "Violence", types.InputReportReasonViolence()),
        ("illegal_weapons", "Illegal goods - Weapons", types.InputReportReasonIllegalDrugs()),
        ("illegal_drugs", "Illegal goods - Drugs", types.InputReportReasonIllegalDrugs()),
        ("fake_docs", "Illegal goods - Fake Documents", types.InputReportReasonOther()),
        ("counterfeit", "Illegal goods - Counterfeit money", types.InputReportReasonOther()),
        ("illegal_other", "Illegal goods - Other", types.InputReportReasonOther()),
        ("adult_csam", "Illegal adult content - Child abuse", types.InputReportReasonChildAbuse()),
        (
            "adult_non_consensual",
            "Illegal adult content - Non-consensual sexual imagery",
            types.InputReportReasonPornography(),
        ),
        (
            "adult_other",
            "Illegal adult content - Other illegal sexual content",
            types.InputReportReasonPornography(),
        ),
        (
            "personal_private_img",
            "Personal data - Private images",
            types.InputReportReasonPersonalDetails(),
        ),
        ("personal_phone", "Personal data - Phone number", types.InputReportReasonPersonalDetails()),
        ("personal_email", "Personal data - Email", types.InputReportReasonPersonalDetails()),
        ("personal_address", "Personal data - Address", types.InputReportReasonPersonalDetails()),
        (
            "personal_other",
            "Personal data - Other personal information",
            types.InputReportReasonPersonalDetails(),
        ),
        ("scam_phishing", "Scam or spam - Phishing", types.InputReportReasonSpam()),
        ("scam_impersonation", "Scam or spam - Impersonation", types.InputReportReasonSpam()),
        ("scam_fraudulent", "Scam or spam - Fraudulent roles", types.InputReportReasonSpam()),
        ("scam_spam", "Scam or spam - Spam", types.InputReportReasonSpam()),
        ("scam_other", "Scam or spam - Other", types.InputReportReasonSpam()),
        ("other", "Other", types.InputReportReasonOther()),
        (
            "not_illegal_take_down",
            "It does not illegal, but it must be taken down",
            types.InputReportReasonOther(),
        ),
    ]


REASONS_LIST = build_reasons()
