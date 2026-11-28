from custom_components.p1p2_bus_controller.bridge import parse_status

LINE = ("* [MON] 2026-11-26 10:30:00 Main: role=main cfg=main state=5 src=HA T_cC=2257 HAage_s=0 intake_cC=1995 "
        "tmo_min=30 off_dC=-5 noReply=589 noEcho=21 foreign=21 lost=0 werr=21 budget=10 anom=6 prof=1 listen_s=2 "
        "sub=1 subch=1 g=7 set=1/61/22/23/11")


def test_parse_status():
    st = parse_status(LINE)
    assert st["role"] == "main" and st["state_name"] == "running"
    assert st["T_cC"] == 2257 and st["off_dC"] == -5 and st["prof"] == 1 and st["g"] == 7
    assert st["set"] == {"power": 1, "mode": "61", "heat_sp": 22, "cool_sp": 23, "fan": "11"}


def test_other_lines_are_not_status():
    assert parse_status("* Main: profile ok v=1 len=732 crc=F21") is None
