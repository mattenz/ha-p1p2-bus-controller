"""Profile format and encoder (pure Python)."""
import json
import os

import pytest

from custom_components.p1p2_bus_controller.learner.encoder import encode
from custom_components.p1p2_bus_controller.learner.profile import (EE_SIZE, MAX_PAYLOAD, SLOT_POLL, Desc, Profile, check,
                                                           crc16)

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "learned-fdyan125-brc1h.json")


@pytest.fixture
def learned():
    with open(FIX) as f:
        return json.load(f)


def test_crc16_ccitt_false():
    assert crc16(b"123456789") == 0x29B1


def test_encode_capture2b(learned):
    prof, rep = encode(learned)
    assert rep.ok, rep.missing
    blob = prof.pack()
    assert check(blob) == (True, "ok")
    assert len(blob) <= EE_SIZE
    # learned cycle: 12 slots without a sub, 20 with; 18 polls incl. 808000; sub reply positions
    assert len(prof.frame0) == 12 and len(prof.frame1) == 20
    assert len(prof.polls) == 18 and 0x80 in prof.polls and 0x40 in prof.polls
    assert prof.sub_pos == (0, 1, 2, 4, 6, 8)
    assert prof.heat_code == 0x61 and prof.cool_code == 0x62
    assert [k for k, *_ in prof.frame0].count(SLOT_POLL) == 3
    names = [d.name for d in prof.descs]
    for h in ("000010", "000011", "000012", "000015", "00001F", "00F030", "00F038", "00F039", "00F03A", "800018",
              "800010", "00F038/sync1", "0000A1", "0000B1"):
        assert h in names
    # model names are learned constants
    f035 = prof.descs[prof.desc_id("00F035")]
    assert f035.template.rstrip(b"\0") == b"RZA125CV1"


def test_check_detects_corruption(learned):
    blob = bytearray(encode(learned)[0].pack())
    blob[40] ^= 0x01
    assert check(bytes(blob)) == (False, "crc")
    blob[0] = 0
    assert check(bytes(blob))[1] == "magic"


def test_not_ready_is_refused(learned):
    learned["readiness"]["checks"]["power on and off seen"] = False
    prof, rep = encode(learned)
    assert prof is None and not rep.ok
    assert any("power" in m for m in rep.missing)


def test_payload_limit():
    p = Profile(descs=[Desc(name="x", hdr=b"\0\0\x10", length=MAX_PAYLOAD + 1)], frame0=[(0, 10, 10)],
                frame1=[(0, 10, 10)], polls=[0x40])
    with pytest.raises(ValueError):
        p.pack()
