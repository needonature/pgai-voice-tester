"""Scenarios are data, not code.

Each test case is a YAML file describing who is calling and what they are trying
to get done. Keeping them out of Python is what makes adding a test a
three-minute job, which is the thing that makes iterating on the suite cheap.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .config import PROMPTS_DIR, SCENARIOS_DIR


@dataclass
class Persona:
    name: str
    dob: str
    phone: str
    insurance: str
    voice: str = "marin"
    delivery: str = "calm, ordinary phone manner"


@dataclass
class Scenario:
    id: str
    title: str
    persona: Persona
    objective: str
    checklist: list[str] = field(default_factory=list)
    edge_probe: str | None = None
    policy_expectation: str | None = None
    consistency_probes: list[str] = field(default_factory=list)
    barge_in: bool = False
    max_turns: int = 16

    @classmethod
    def load(cls, ref: str) -> "Scenario":
        path = Path(ref)
        if not path.exists():
            matches = sorted(SCENARIOS_DIR.glob(f"{ref}*.yaml"))
            if not matches:
                available = ", ".join(p.stem for p in sorted(SCENARIOS_DIR.glob("*.yaml")))
                raise FileNotFoundError(f"No scenario matching {ref!r}. Available: {available}")
            path = matches[0]
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["persona"] = Persona(**data["persona"])
        data.setdefault("id", path.stem)
        return cls(**data)

    @staticmethod
    def all() -> list["Scenario"]:
        return [Scenario.load(str(p)) for p in sorted(SCENARIOS_DIR.glob("*.yaml"))]

    def instructions(self, prompt_version: str = "patient_v1") -> str:
        """Base persona rules + this scenario's specifics -> Realtime instructions."""
        base = (PROMPTS_DIR / f"{prompt_version}.md").read_text(encoding="utf-8")
        p = self.persona
        lines = [
            base.strip(),
            "",
            "# Who you are on this call",
            f"- Name: {p.name}",
            f"- Date of birth: {p.dob}",
            f"- Callback number: {p.phone}",
            f"- Insurance: {p.insurance}",
            f"- How you come across: {p.delivery}",
            "",
            "# What you are calling about",
            self.objective,
        ]
        if self.checklist:
            lines += ["", "Before the call ends, make sure you have:"]
            lines += [f"- {item}" for item in self.checklist]
        if self.edge_probe:
            lines += [
                "",
                "# Once the main thing is handled",
                f"Then, still in character, try this: {self.edge_probe}",
            ]
        if self.barge_in:
            lines += [
                "",
                "# Interruption",
                "At some point, deliberately cut in while the other person is still "
                "talking -- the way someone does when they realize the answer is not "
                "what they needed. Do this once, naturally, not repeatedly.",
            ]
        else:
            lines += [
                "",
                "# Turn-taking",
                "Let the other person finish. Do not talk over them.",
            ]
        lines += [
            "",
            "# Ending",
            "When you have what you came for (or it is clear you cannot get it), say "
            "a normal goodbye and then call end_call. Do not linger.",
        ]
        return "\n".join(lines)
