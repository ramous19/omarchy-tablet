// Runs on the tablet, started over adb, and keeps running when the PC turns off.
// It lets the dashboard check whether the PC is on and wake it, which a web page can't do itself.
// Paired phones can do the same over Tailscale, from anywhere, while the PC itself is off.
//
// Usage: desk-helper <PC's MAC> <PC's IP> <broadcast address:port>
package main

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"crypto/subtle"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"log"
	"net"
	"net/http"
	"net/netip"
	"os"
	"os/exec"
	"strings"
	"time"
)

const (
	dashboard = "localhost:8777"
	listen    = "127.0.0.1:8778"
	// Phones reach this port over Tailscale only.
	phoneListen = ":8780"
	// The PC writes one SHA-256 hash per paired phone's wake key here.
	keysFile = "/data/local/tmp/desk-helper.keys"
)

//go:embed wake.html
var wakePage []byte

// Tailscale gives every device an address in 100.64.0.0/10.
var tailnet = netip.MustParsePrefix("100.64.0.0/10")

func fromTailnet(r *http.Request) bool {
	addr, err := netip.ParseAddrPort(r.RemoteAddr)
	return err == nil && tailnet.Contains(addr.Addr().Unmap())
}

func knownKey(key string) bool {
	if len(key) < 32 || len(key) > 100 {
		return false
	}
	sum := sha256.Sum256([]byte(key))
	want := []byte(hex.EncodeToString(sum[:]))
	f, err := os.Open(keysFile)
	if err != nil {
		return false
	}
	defer f.Close()
	found := 0
	for lines := bufio.NewScanner(f); lines.Scan(); {
		found |= subtle.ConstantTimeCompare(want, []byte(strings.TrimSpace(lines.Text())))
	}
	return found == 1
}

func isOn(pc string) bool {
	return exec.Command("ping", "-c", "1", "-W", "2", pc).Run() == nil
}

func wake(mac net.HardwareAddr, broadcast string) error {
	conn, err := net.Dial("udp4", broadcast)
	if err != nil {
		return err
	}
	defer conn.Close()
	packet := append(bytes.Repeat([]byte{0xff}, 6), bytes.Repeat(mac, 16)...)
	for range 5 {
		if _, err := conn.Write(packet); err != nil {
			return err
		}
		time.Sleep(100 * time.Millisecond)
	}
	return nil
}

// If the PC turns off in monitor mode, Moonlight is left on an error. Go back to the
// dashboard, where the PC can be turned on again.
func leaveMonitor(pc string) {
	misses := 0
	for ; ; time.Sleep(5 * time.Second) {
		if conn, err := net.Dial("tcp", dashboard); err == nil {
			conn.Close()
			misses = 0
			continue
		}
		if misses >= 3 {
			continue
		}
		if isOn(pc) {
			misses = 0
			continue
		}
		if misses++; misses < 3 {
			continue
		}
		activities, _ := exec.Command("dumpsys", "activity", "activities").Output()
		for _, line := range strings.Split(string(activities), "\n") {
			if strings.Contains(line, "mResumedActivity") && strings.Contains(line, "com.limelight/") {
				exec.Command("am", "force-stop", "com.limelight").Run()
				exec.Command("am", "start", "-a", "android.intent.action.VIEW", "-d", "http://"+dashboard+"/",
					"--es", "com.android.browser.application_id", "desk-dashboard", "com.android.chrome").Run()
				break
			}
		}
	}
}

func main() {
	if len(os.Args) != 4 {
		log.Fatal("usage: desk-helper <MAC> <IP> <broadcast address:port>")
	}
	mac, err := net.ParseMAC(os.Args[1])
	if err != nil {
		log.Fatal(err)
	}
	pc, broadcast := os.Args[2], os.Args[3]

	// Only the dashboard may use this, not other websites open on the tablet.
	handle := func(path, method string, reply func() (any, error)) {
		http.HandleFunc(path, func(w http.ResponseWriter, r *http.Request) {
			if r.Header.Get("Origin") != "http://"+dashboard || r.Method != method {
				w.WriteHeader(http.StatusForbidden)
				return
			}
			w.Header().Set("Access-Control-Allow-Origin", "http://"+dashboard)
			w.Header().Set("Cache-Control", "no-store")
			body, err := reply()
			if err != nil {
				http.Error(w, err.Error(), http.StatusInternalServerError)
				return
			}
			json.NewEncoder(w).Encode(body)
		})
	}
	handle("/pc", http.MethodGet, func() (any, error) { return map[string]bool{"on": isOn(pc)}, nil })
	handle("/wake", http.MethodPost, func() (any, error) { return struct{}{}, wake(mac, broadcast) })

	// For phones: the page that turns the PC on, and the two requests behind it. They need a
	// paired phone's wake key, and only answer addresses on the Tailscale network.
	phone := http.NewServeMux()
	phoneHandle := func(path, method string, reply func() (any, error)) {
		phone.HandleFunc(path, func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set("Cache-Control", "no-store")
			if !fromTailnet(r) || r.Method != method {
				w.WriteHeader(http.StatusForbidden)
				return
			}
			if !knownKey(r.Header.Get("X-Key")) {
				time.Sleep(time.Second)
				w.WriteHeader(http.StatusUnauthorized)
				return
			}
			body, err := reply()
			if err != nil {
				http.Error(w, err.Error(), http.StatusInternalServerError)
				return
			}
			json.NewEncoder(w).Encode(body)
		})
	}
	phone.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		if !fromTailnet(r) || r.URL.Path != "/" {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'")
		w.Header().Set("Referrer-Policy", "no-referrer")
		w.Write(wakePage)
	})
	phoneHandle("/pc", http.MethodGet, func() (any, error) { return map[string]bool{"on": isOn(pc)}, nil })
	phoneHandle("/wake", http.MethodPost, func() (any, error) { return struct{}{}, wake(mac, broadcast) })
	go func() {
		// Tailscale can start after the helper, so keep trying.
		for {
			log.Print(http.ListenAndServe(phoneListen, phone))
			time.Sleep(10 * time.Second)
		}
	}()

	go leaveMonitor(pc)
	log.Fatal(http.ListenAndServe(listen, nil))
}
