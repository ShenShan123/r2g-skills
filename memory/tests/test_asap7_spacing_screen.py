import sys
from pathlib import Path
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import asap7_spacing_screen as spacing


def test_no_unpinned_source(tmp_path):
    deck=tmp_path/'x'
    deck.write_text('not a verified deck')
    with pytest.raises(ValueError):
        spacing.diagnostic(deck,deck)


def test_no_empty_success(tmp_path):
    xml=tmp_path/'x'
    xml.write_text('<report-database><categories/><items/></report-database>')
    with pytest.raises(ValueError):
        spacing.count(xml)


def test_distinguish_raw_and_candidate(tmp_path):
    labels=['base_M1.S.2','base_M1.S.3','M1.S.2','M1.S.3','M4.S.5']
    xml=tmp_path/'x'
    xml.write_text('<report-database><categories>'+''.join(f'<category><name>{x}</name></category>' for x in labels)+
        '</categories><items>'+''.join(f'<item><category>{x}</category></item>' for x in labels[2:])+
        '</items></report-database>')
    assert spacing.count(xml)==dict(zip(labels,[0,0,1,1,1]))
