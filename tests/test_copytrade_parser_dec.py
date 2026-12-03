"""Parser cases from the channels added on 3 Dec 2026: TRADE WITH JAMES and Volatility 75 STUNNER."""
from backend.copytrade.parser import parse_message


def test_math_bold_header_is_a_signal_not_a_stop_move():
    p = parse_message("𝙓𝘼𝙐𝙐𝙎𝘿 𝙎𝙀𝙇𝙇 𝙉𝙊𝙒\nENTRY ZONE: 4012 – 4017\nTP 1: 4010\nTP 2: 4000\n🔴SL: 4022\n"
                      "Execution depends on confirmation and your money management")
    assert (p.kind, p.symbol, p.side, p.sl, p.tps) == ("OPEN", "XAUUSD", "SELL", 4022.0, [4010.0, 4000.0])
    assert (p.entry_low, p.entry_high) == (4012.0, 4017.0)


def test_emoji_between_label_and_price():
    p = parse_message("GOLD BUY NOW\nBuy @ 4045 - 4040\nSL🔴4035\nTP✅4055\nTP✅4065")
    assert (p.kind, p.side, p.entry, p.sl, p.tps) == ("OPEN", "BUY", 4045.0, 4035.0, [4055.0, 4065.0])


def test_labelled_entry_beats_a_count_after_buy():
    p = parse_message("GOLD BUY 2\nEntry Zone: 3898\nsl: 3888\ntp 1: 3904\ntp 2: 3913")
    assert (p.entry, p.sl, p.tps) == (3898.0, 3888.0, [3904.0, 3913.0])


def test_targets_in_pips_are_priced_from_the_entry():
    p = parse_message("High risk XAUUSD SELL\nEntry Zones: 3973 - 3980\nSl: 3983\nTP: 50PIPS\nTP: 100PIPS")
    assert p.kind == "OPEN" and p.tps == [3968.0, 3963.0]


def test_pip_results_are_not_targets():
    assert parse_message("GOLD HIT TP2 RUNNING 169 PIPS").kind != "OPEN"
    assert parse_message("TP1 90pips\nEasy bro! Gold sell has smashed tp1").kind != "OPEN"


def test_synthetic_name_digits_are_not_the_entry():
    for t, side in (("Buy v75 1s\nSL 7351\nPlease risk wisely", "BUY"), ("Sell v75 1s\nSL 7001.80\n.", "SELL")):
        p = parse_message(t)
        assert (p.kind, p.symbol, p.side, p.entry) == ("OPEN", "Volatility 75 (1s) Index", side, None)
        assert p.sl is not None and p.complete


def test_filler_characters_are_ignored():
    p = parse_message("Gold buy now: 4192.5\nsl: 4182.5\nᅠ ￴￴￴￴ᅠᅠ ￴￴￴￴⁣ ⁣ ⁣\ntp 1: 4198.5\ntp 2: 4207.5")
    assert (p.kind, p.entry, p.sl, p.tps) == ("OPEN", 4192.5, 4182.5, [4198.5, 4207.5])


def test_collect_half_and_all():
    p = parse_message("GOLD HIT OUR 1ST TP 100+PIPS ! / Collect another half and hold 1-2 layers to tp 2 guys !")
    assert (p.kind, p.close_fraction) == ("CLOSE", 0.5)
    p = parse_message("GOLD DONE HIT OUR 2ND TP 239+PIPS\nCollect all of the layers now and enjoy the profit everyone.")
    assert (p.kind, p.close_fraction) == ("CLOSE", 1.0)
    p = parse_message("HIT TP⚡️⚡️\nGold Sell 145+ Pips\nCollect all or half & BE+ ur entries")
    assert (p.kind, p.close_fraction, p.also_breakeven) == ("CLOSE", 0.5, True)
    assert parse_message("Collect more of your layers guys and hold 1-2 layers to our TP2.").kind == "NONE"


def test_be_plus_your_entries():
    p = parse_message("Trade Active ✅️✅️\nGold Buy Running 65+ Pips\nScalpers secure ur Profits & BE+ ur entries")
    assert p.kind == "BREAKEVEN"


def test_top_layer_close_with_breakeven():
    p = parse_message("+90Pips almost TP1.\nClose the top layer and secure with breakeven.")
    assert (p.kind, p.close_fraction, p.also_breakeven) == ("CLOSE", 0.5, True)


def test_stunner_partial_profits():
    for t in ("Take partial profits as TP1", "Take partial profits on v75 1s as TP2", "Take profits as TP2"):
        p = parse_message(t)
        assert (p.kind, p.close_fraction) == ("CLOSE", 0.5), t


def test_promo_minutes_are_not_an_entry():
    t = ("📊XAUUSD SELL 3540📊Sellllll\nhttps://t.me/x\n📊TP 3537📊\n📊TP 3534📊\n📊TP 3625📊\n📊SL. 3548📊\n"
         "𝗩𝗜𝗣 𝗚𝗥𝗢𝗨𝗣 𝗢𝗣𝗘𝗡 3 𝗠𝗜𝗡𝗨𝗧𝗘𝗦 𝗝𝗢𝗹𝗡 𝗙𝗔𝗦𝗧")
    p = parse_message(t)
    assert (p.entry, p.sl, p.tps) == (3540.0, 3548.0, [3537.0, 3534.0])


def test_a_stop_typo_far_from_entry_and_targets_is_dropped():
    p = parse_message("⬆️ GOLD BUY NOW⬆️\n💸Entry @ 4352\n⏩ Targets: 4357 🔜4362\n🛑 STOP LOSS : 437")
    assert (p.kind, p.entry, p.sl, p.complete) == ("OPEN", 4352.0, None, False)


def test_stop_and_targets_in_pips():
    p = parse_message("Gold BUY Now\nOpen trade 4019-4025\nSet TP 100+ Pips\nStop loss 60 Pips\nConfirm")
    assert (p.entry, p.sl, p.tps) == (4025.0, 4019.0, [4035.0])
    p = parse_message("XAUUSD BUY 4000\nSL 3990\nTP1 50 pips\nTP2: 100 pips")
    assert p.tps == [4005.0, 4010.0]


def test_thousands_separators_with_decimals():
    p = parse_message("🔵 QAS VIP SIGNAL\nVolatility 75 Index — M15\nDirection: BUY 🔵\n"
                      "Entry Zone: 51,100.00 – 51,200.00\nSL: 50,700.00\nTP1: 51,456.00\nTP2: 51,800.00")
    assert (p.entry_low, p.entry_high, p.sl, p.tps) == (51100.0, 51200.0, 50700.0, [51456.0, 51800.0])
