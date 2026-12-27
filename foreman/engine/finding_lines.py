"""The line a run's Activity shows for a finding reported from it (ADR-0045 section 2, rule 4)."""

from __future__ import annotations

from ..domain.models import Event, Run
from ..history.records import RunRecords
from ..mutations.findings import ReportedFinding


def finding_line(records: RunRecords, run: Run, reported: ReportedFinding) -> Event:
    """The event of a report or a sighting, for the transaction that writes the finding to save."""

    finding = reported.finding
    return records.run_event(
        run,
        "engine.finding_sighted" if reported.sighting else "engine.finding_reported",
        {
            "finding_id": finding.id,
            "finding_key": finding.finding_key,
            "title": finding.title,
            "severity": finding.severity,
            "path": finding.path,
            **(
                {"came_back": reported.came_back.finding_key}
                if reported.came_back is not None
                else {}
            ),
        },
    )


__all__ = ["finding_line"]
