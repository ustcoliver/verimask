package main

import (
	"encoding/json"
	"flag"
	"fmt"
	verimask "github.com/ustcoliver/verimask/circuits"
	"os"
	"path/filepath"
)

func main() {
	mode := flag.String("mode", "verify", "Verify a buyer proposal")
	trusted := flag.String("trusted", "", "Buyer's trusted request.json beside VK-only directories")
	proposal := flag.String("proposal", "", "Received public proof directory")
	delivery := flag.String("delivery", "", "Optional delivered data/openings JSON, separate from proposal")
	history := flag.String("history", "", "Buyer-owned session history; required for cross-round uniqueness")
	flag.Parse()
	if err := run(*mode, *trusted, *proposal, *delivery, *history); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func run(mode, trusted, proposal, delivery, historyPath string) error {
	if mode != "verify" || trusted == "" || proposal == "" {
		return fmt.Errorf("verify requires -trusted and -proposal")
	}
	var history verimask.RoundHistory
	if historyPath != "" {
		// Serialize local invocations. A crash leaves a visible lock for explicit
		// recovery instead of silently accepting two deliveries against one state.
		lock, err := os.OpenFile(historyPath+".lock", os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if err != nil {
			return fmt.Errorf("buyer history lock: %w", err)
		}
		lock.Close()
		defer os.Remove(historyPath + ".lock")
		if _, err := os.Stat(historyPath); err == nil {
			if err := verimask.ReadRoundJSON(historyPath, &history); err != nil {
				return err
			}
		} else if !os.IsNotExist(err) {
			return err
		}
	}
	var config verimask.RoundReceiverConfig
	if err := verimask.ReadRoundJSON(trusted, &config); err != nil {
		return err
	}
	ch, ro, pc, err := config.LoadVerifiers(filepath.Dir(trusted))
	if err != nil {
		return err
	}
	round, err := verimask.VerifyRound(proposal, config.Request, ch, ro, pc)
	if err != nil {
		return err
	}
	if historyPath != "" {
		if err := history.Check(round); err != nil {
			return err
		}
	}
	if delivery != "" {
		var data verimask.RoundDelivery
		if err = verimask.ReadRoundJSON(delivery, &data); err != nil {
			return err
		}
		if err = round.CheckDelivery(data); err != nil {
			return err
		}
		if historyPath != "" {
			if err := history.Accept(round); err != nil {
				return err
			}
			raw, err := json.MarshalIndent(history, "", "  ")
			if err != nil {
				return err
			}
			f, err := os.OpenFile(historyPath+".tmp", os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
			if err != nil {
				return err
			}
			defer os.Remove(historyPath + ".tmp")
			_, writeErr := f.Write(append(raw, '\n'))
			if writeErr == nil {
				writeErr = f.Sync()
			}
			closeErr := f.Close()
			if writeErr != nil {
				return writeErr
			}
			if closeErr != nil {
				return closeErr
			}
			if err := os.Rename(historyPath+".tmp", historyPath); err != nil {
				return err
			}
		}
	}
	return json.NewEncoder(os.Stdout).Encode(map[string]any{"proofs_verified": true, "delivery_checked": delivery != "", "session_history_checked": historyPath != "", "backend": config.RO.Backend, "records": config.Request.Records})
}
