// Runs on the tablet, started over adb, and keeps running when the PC turns off.
// It lets the dashboard check whether the PC is on and wake it, which a web page can't do itself.
//
// Usage: desk-helper <PC's MAC> <PC's IP> <broadcast address:port>
package main

import (
	"bytes"
	"encoding/json"
	"log"
	"net"
	"net/http"
	"os"
	"os/exec"
	"strings"
	"time"
)

const (
	dashboard = "localhost:8777"
	listen    = "127.0.0.1:8778"
)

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

	go leaveMonitor(pc)
	log.Fatal(http.ListenAndServe(listen, nil))
}
