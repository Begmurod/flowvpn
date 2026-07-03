import base64

import aggregator as a


def test_parse_protocols():
    assert a.parse_line("vless://u@1.2.3.4:443?type=tcp#n")["host"] == "1.2.3.4"
    assert a.parse_line("trojan://p@h.com:8443#n")["port"] == 8443
    assert a.parse_line("ss://YWVzLTI1Ni1nY206cGFzcw==@1.2.3.5:8388#n")["proto"] == "ss"
    ssb = "ss://" + base64.b64encode(b"aes-256-gcm:pass@1.2.3.6:8389").decode() + "#n"
    assert a.parse_line(ssb)["port"] == 8389
    assert a.parse_line("hysteria2://x@1.2.3.7:443#n")["udp"] is True
    vm = "vmess://" + base64.b64encode(b'{"add":"1.2.3.8","port":"443","ps":"vm"}').decode()
    assert a.parse_line(vm)["host"] == "1.2.3.8"
    assert a.parse_line("ipv6 vless://u@[2606:4700::1111]:443#n") is not None
    assert a.parse_line("это не конфиг") is None


def test_glued_name_extraction():
    # имя сервера склеено перед схемой — регулярка должна вытащить чистый конфиг
    text = "🇩🇪 сервер хелндvless://u@9.9.9.9:443#x  trojan://p@8.8.8.8:443#y"
    found = a.CONFIG_RE.findall(text)
    assert any(f.startswith("vless://9") is False for f in found)  # есть совпадения
    vless = [f for f in found if f.startswith("vless://")][0]
    n = a.parse_line(vless)
    assert n["host"] == "9.9.9.9" and n["proto"] == "vless"
    assert len(found) >= 2  # поймали оба конфига из одной строки


def test_dedup_and_build():
    n1 = a.parse_line("vless://u@1.1.1.1:443#a")
    n2 = a.parse_line("trojan://p@2.2.2.2:443#b")
    assert len(a._dedup([n1, n1, n2])) == 2
    for n in (n1, n2):
        n["alive"] = True
        n["latency"] = 10
    sub = a.build_subscription([], [n1, n2])
    assert len(base64.b64decode(sub).decode().splitlines()) == 2


def test_maybe_decode_subscription():
    enc = base64.b64encode(b"vless://u@h:1#n\ntrojan://p@h:2#m").decode()
    assert "://" in a.maybe_decode_subscription(enc)
    assert "://" in a.maybe_decode_subscription("vless://u@h:1#n")  # уже plaintext
