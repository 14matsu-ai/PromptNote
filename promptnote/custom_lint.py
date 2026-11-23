from dataclasses import dataclass

from PySide6.QtCore import QRegularExpression

from .core.lint import Diagnostic, Severity


CUSTOM_RULE_SEVERITY = Severity.WARNING
CUSTOM_RULE_PREFIX = "CUSTOM-"


@dataclass(frozen=True, slots=True)
class CustomLintRule:
    name: str = ""
    pattern: str = ""
    regex: bool = False
    match_case: bool = False
    message: str = ""

    def expression(self):
        pattern = self.pattern
        if self.regex:
            # Limit backtracking because matching also runs while the user types.
            pattern = "(*LIMIT_MATCH=100000)(*LIMIT_DEPTH=1000)" + pattern
        else:
            pattern = QRegularExpression.escape(pattern)
        options = QRegularExpression.PatternOption.UseUnicodePropertiesOption
        if not self.match_case:
            options |= QRegularExpression.PatternOption.CaseInsensitiveOption
        return QRegularExpression(pattern, options)


def read_custom_rules(settings):
    return {key: CustomLintRule(**fields) for key, fields in settings.get("custom_lint_rules", {}).items()}


def compile_custom_rules(settings):
    compiled = {}
    for key, rule in read_custom_rules(settings).items():
        expression = rule.expression()
        if rule.pattern and expression.isValid():
            compiled[key] = (expression, rule.message or rule.name)
    return compiled


def custom_findings(source, rules, levels):
    findings = []
    offsets = None
    for key, (expression, message) in rules.items():
        level = levels.get(key, CUSTOM_RULE_SEVERITY)
        if level == "Off":
            continue
        matches = expression.globalMatch(source)
        if not matches.hasNext():
            continue
        if offsets is None:
            # Qt reports UTF-16 positions in the raw string, including both characters of CRLF.
            offsets = [0]
            for offset, character in enumerate(source, 1):
                offsets.extend([offset] * (2 if ord(character) > 0xFFFF else 1))
        severity = Severity(level)
        while matches.hasNext():
            match = matches.next()
            start, end = offsets[match.capturedStart()], offsets[match.capturedEnd()]
            findings.append(Diagnostic(key, severity, message, start, end))
    return findings
