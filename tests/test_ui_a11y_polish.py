"""Accessibility contract tests for UI focus ring contrast and badge aria-labels (#47)."""

from __future__ import annotations

from app.config_store import REPO_ROOT


def test_index_html_has_accessible_aria_labels():
    html = (REPO_ROOT / "app" / "templates" / "index.html").read_text(encoding="utf-8")
    assert 'aria-label="Toggle light or dark theme"' in html
    assert 'aria-label="Workflow execution mode: Hybrid"' in html


def test_style_css_defines_high_contrast_tab_and_badge_focus_rings():
    css = (REPO_ROOT / "app" / "static" / "css" / "style.css").read_text(encoding="utf-8")
    assert '[role="tab"]:focus-visible, .badge:focus-visible' in css
    assert "outline: 3px solid var(--focus);" in css
