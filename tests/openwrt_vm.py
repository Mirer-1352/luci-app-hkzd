"""Install the built package on a disposable OpenWrt disk and use its real LuCI UI.

All listeners bind to the CI machine's loopback. The guest sees a synthetic LAN.
Run via VM_TEST=1 bash tests/build.sh 24.10 (or 25.12) with the CI dependencies.
"""

import base64
import functools
import http.server
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pexpect
from playwright.sync_api import sync_playwright


DISK, PACKAGE = map(Path, sys.argv[1:])
SCREENS = Path(__file__).resolve().parent / "screens"
GATEWAY = "192.0.2.2"
URL = "http://127.0.0.1:18080/cgi-bin/luci/admin/services/hkzd"
LOGIN = "ci"
PASSWORD = secrets.token_hex(12) + " '$!#"


def start_guest():
    vm = pexpect.spawn("qemu-system-x86_64", [
        "-m", "384", "-display", "none", "-monitor", "none", "-serial", "stdio",
        "-drive", f"file={DISK},format=raw,if=virtio", "-snapshot",
        "-nic", "user,model=e1000,net=192.0.2.0/24,"
                "hostfwd=tcp:127.0.0.1:18080-192.0.2.15:80,"
                "hostfwd=tcp:127.0.0.1:21112-192.0.2.15:11112",
    ], encoding="utf-8", codec_errors="replace", timeout=150)
    enter_shell(vm)
    return vm


def enter_shell(vm):
    vm.expect("Please press Enter|Please press ENTER|root@OpenWrt")
    vm.sendline("")
    vm.expect(r"root@.*?:.*?#")


def run(vm, command, timeout=90, quiet=False):
    marker = secrets.token_hex(5)
    vm.sendline(command + "; printf '\\n" + marker + "=%d\\n' $?")
    vm.expect(marker + r"=(\d+)", timeout=timeout)
    output = vm.before.replace("\r", "").replace(PASSWORD, "***")
    if not quiet:
        print(output[-2200:])
    if int(vm.match.group(1)):
        raise RuntimeError("guest command failed: " + command)
    return output


def install(vm):
    # The serial shell is accessible before firstboot creates /etc/config/network.
    run(vm, "until uci -q get network.lan.proto && pidof rpcd && pidof uhttpd && "
            "ip -4 addr show br-lan | grep -q 'inet '; do sleep 2; done; ip route", 180)
    run(vm, "uci set network.lan.ipaddr=192.0.2.15 && uci set network.lan.netmask=255.255.255.0 && "
            "uci set network.lan.gateway=192.0.2.2 && uci set network.lan.dns=192.0.2.3 && "
            "uci set uhttpd.main.redirect_https=0 && uci commit && "
            "/etc/init.d/network restart && /etc/init.d/uhttpd restart")
    run(vm, "until ip -4 addr show br-lan | grep -q '192.0.2.15/' && "
            "ip route | grep -q 'default via 192.0.2.2'; do sleep 1; done; ip -4 addr; ip route")
    run(vm, f"cd /tmp && wget -O {PACKAGE.name} http://{GATEWAY}:18081/{PACKAGE.name}")
    arp = run(vm, "cat /proc/net/arp")
    mac = re.search(r"192\.0\.2\.2\s+\S+\s+\S+\s+([0-9a-fA-F:]{17})", arp).group(1)
    if PACKAGE.suffix == ".ipk":
        run(vm, "opkg update || opkg update", 300)
        run(vm, f"opkg install /tmp/{PACKAGE.name}", 300)
    else:
        run(vm, "apk update || apk update", 300)
        run(vm, f"apk add --allow-untrusted /tmp/{PACKAGE.name}", 300)
    run(vm, "test $(ls -l /etc/config/hkzd | cut -c1-10) = -rw------- && /etc/init.d/hkzd enabled && "
            "test $(uci get hkzd.main.enabled) = 0 && ! /etc/init.d/hkzd running")
    run(vm, "cd /usr/lib/hkzd && python3 -B -c 'import bridge, b6a, mqtt' && "
            "ubus call service list '{\"name\":\"hkzd\"}'")
    return mac


def exercise_ui(page, mac):
    page.set_default_timeout(30000)
    page.on("pageerror", lambda error: print("browser (login or settings):", str(error)[:300]))
    page.goto(URL, wait_until="domcontentloaded", timeout=60000)
    # Bootstrap moves the login form into a modal asynchronously. Wait for the
    # visible button rather than sending Enter to the original hidden template.
    page.locator("input[name=luci_username]:visible").fill("root")
    page.get_by_role("button", name="Log in", exact=True).click()
    page.locator("#hkzd-status").wait_for(timeout=60000)
    page.locator("#cbi-hkzd-main-enabled input[type=checkbox]").check(force=True)
    field = page.locator("#cbi-hkzd-main-device_mac")
    dropdown = field.locator(".cbi-dropdown")
    if dropdown.count():
        dropdown.click()
        item = field.locator('li[data-value="' + mac + '" i]:visible')
        if item.count():
            item.first.click()
        else:
            entry = field.locator("input.create-item-input:visible")
            entry.fill(mac)
            entry.press("Enter")
    else:
        field.locator("input").fill(mac)
    page.get_by_text("MQTT 服务器", exact=True).first.click()
    for key, value in [("mqtt_host", GATEWAY), ("mqtt_port", "18884"),
                       ("mqtt_user", LOGIN), ("mqtt_password", PASSWORD)]:
        page.locator("#cbi-hkzd-main-" + key + " input").first.fill(value)
    page.locator(".cbi-button-apply").first.click()
    page.locator("#hkzd-status").get_by_text("运行中", exact=True).wait_for(timeout=70000)
    page.get_by_text("监测仪", exact=True).first.click()


def send_sample(vm, mac, after_boot=False):
    # Slirp's virtual gateway sends this traffic to a disposable guest listener.
    run(vm, "python3 -c 'import socket; s=socket.socket(); s.bind((\"\",11112)); s.listen(); "
            "exec(\"while True: s.accept()[0].recv(1024)\")' >/tmp/listener.log 2>&1 & sleep 1")
    text = f"ECHO C5,a,b,{mac.replace(':', '')},c,12,d,23.5,61,706,0.12,0.019\r\n"
    record = b"ECHO " + base64.b64encode(text.encode()) + b"\r\n"
    topic = "hkzd/b6a/" + mac.replace(":", "").lower() + "/state"
    with subprocess.Popen([
        "mosquitto_sub", "-h", "127.0.0.1", "-p", "18884", "-u", LOGIN, "-P", PASSWORD,
        "-t", topic if after_boot else "#", "-C", "1" if after_boot else "7", "-W", "45", "-v",
    ], stdout=subprocess.PIPE, text=True) as subscriber:
        time.sleep(1)
        for _ in range(3):
            with socket.create_connection(("127.0.0.1", 21112), timeout=5) as client:
                client.sendall(record)
            time.sleep(2)
            if subscriber.poll() is not None:
                break
        output, _ = subscriber.communicate(timeout=50)
        assert subscriber.returncode == 0, "missing MQTT messages"
    messages = {t: json.loads(p) for t, p in (line.split(" ", 1) for line in output.splitlines())}
    topics = [t for t in messages if t.startswith("homeassistant/sensor/")]
    assert messages[topic] == dict(pm25=12, temperature=23.5, humidity=61, co2=706,
                                   tvoc=0.12, formaldehyde=0.019)
    if after_boot:
        return
    assert len(topics) == 6
    assert all(messages[t]["state_topic"] == topic for t in topics)
    print("Received six discovery configurations and a complete QoS 1 sample.")


def check_data(vm, page, mac):
    send_sample(vm, mac)
    page.locator("#hkzd-status").get_by_text("706", exact=True).wait_for()
    page.locator("#hkzd-status").get_by_text(re.compile("已确认")).wait_for()
    panel = page.locator("#cbi-hkzd")
    panel.screenshot(path=SCREENS / "desktop.png")
    page.set_viewport_size({"width": 390, "height": 844})
    panel.screenshot(path=SCREENS / "mobile.png")
    # Bootstrap deliberately extends the tab bar 5px into the page gutters.
    # Check the viewport and each of our status cells, not the inner form box.
    for tab in ["监测仪", "MQTT 服务器", "Home Assistant"]:
        panel.get_by_text(tab, exact=True).first.click()
        widths = panel.evaluate("""p => ({
            viewport: innerWidth, page: document.documentElement.scrollWidth,
            clipped: Array.from(p.querySelectorAll('#hkzd-status .hkzd-row > div'))
                .filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.innerText)
        })""")
        print("Mobile layout:", tab, widths)
        assert widths["page"] <= widths["viewport"] + 1 and not widths["clipped"], widths
    panel.get_by_text("监测仪", exact=True).first.click()
    page.set_viewport_size({"width": 1280, "height": 900})
    run(vm, "test $(ls -l /etc/config/hkzd | cut -c1-10) = -rw------- && /etc/init.d/hkzd running")
    page.locator("#cbi-hkzd-main-enabled input[type=checkbox]").uncheck(force=True)
    page.locator(".cbi-button-apply").first.click()
    page.locator("#hkzd-status").get_by_text("停用", exact=True).wait_for(timeout=60000)
    run(vm, "test $(uci get hkzd.main.enabled) = 0 && ! /etc/init.d/hkzd running")


def reboot_check(vm, mac):
    # Enable on disk without starting the daemon. Only the next boot can start it.
    run(vm, "uci set hkzd.main.enabled=1 && uci commit hkzd && sync")
    vm.sendline("reboot")
    vm.expect("Please press Enter|Please press ENTER", timeout=180)
    vm.sendline("")
    vm.expect(r"root@.*?:.*?#")
    run(vm, "until grep -q '\"capturing\": true' /tmp/run/hkzd/status.json 2>/dev/null && "
            "ip route | grep -q 'default via 192.0.2.2'; do sleep 2; done; "
            "/etc/init.d/hkzd running && test $(uci get hkzd.main.enabled) = 1", 180)
    send_sample(vm, mac, after_boot=True)
    print("Verified persistent configuration and automatic restart after guest reboot.")


def test(vm):
    mac = install(vm)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome"))
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        try:
            exercise_ui(page, mac)
            check_data(vm, page, mac)
        except Exception:
            page.screenshot(path=SCREENS / "failed.png", full_page=True)
            print(page.locator("body").inner_text()[-1500:].replace(PASSWORD, "***"))
            raise
        finally:
            browser.close()
    reboot_check(vm, mac)


def main():
    SCREENS.mkdir(exist_ok=True)
    os.chdir(DISK.parent)
    subprocess.run(["mosquitto_passwd", "-c", "-b", "login", LOGIN, PASSWORD], check=True)
    Path("broker.conf").write_text("listener 18884 127.0.0.1\nallow_anonymous false\n"
                                   f"password_file {Path('login').resolve()}\n")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=PACKAGE.parent)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 18081), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        broker = subprocess.Popen(["mosquitto", "-c", "broker.conf"])
        try:
            vm = start_guest()
            try:
                test(vm)
            except Exception:
                run(vm, "logread | grep -iE 'hkzd|python|rpcd' | tail -30; "
                        "cat /tmp/run/hkzd/status.json; ip addr; true")
                raise
            finally:
                vm.close(force=True)
        finally:
            broker.terminate()
            broker.wait()


if __name__ == "__main__":
    main()
