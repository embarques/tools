// Decode importer BSON using the active API models, rather than duplicate structs.
package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"

	"github.com/embarques/emsys-api/internal/barcode"
	"github.com/embarques/emsys-api/internal/city"
	"github.com/embarques/emsys-api/internal/container"
	"github.com/embarques/emsys-api/internal/core"
	"github.com/embarques/emsys-api/internal/customer"
	"github.com/embarques/emsys-api/internal/delivery"
	"github.com/embarques/emsys-api/internal/employee"
	incomestatement "github.com/embarques/emsys-api/internal/income_statement"
	"github.com/embarques/emsys-api/internal/invoice"
	invoicedescription "github.com/embarques/emsys-api/internal/invoice_description"
	"github.com/embarques/emsys-api/internal/journal"
	"github.com/embarques/emsys-api/internal/pickup"
	"github.com/embarques/emsys-api/internal/user"
	"go.mongodb.org/mongo-driver/bson"
)

func run() error {
	constructors := map[string]func() any{
		"branch":              func() any { return &core.Branch{} },
		"customer":            func() any { return &customer.Customer{} },
		"employee":            func() any { return &employee.Employee{} },
		"user":                func() any { return &user.User{} },
		"container":           func() any { return &container.Container{} },
		"delivery":            func() any { return &delivery.Delivery{} },
		"pickup":              func() any { return &pickup.Pickup{} },
		"invoice":             func() any { return &invoice.Invoice{} },
		"detail":              func() any { return &invoice.InvoiceDetail{} },
		"barcode":             func() any { return &barcode.Barcode{} },
		"journal":             func() any { return &journal.Journal{} },
		"income_statement":    func() any { return &incomestatement.IncomeStatement{} },
		"city":                func() any { return &city.City{} },
		"invoice_description": func() any { return &invoicedescription.InvoiceDescription{} },
	}
	scanner := bufio.NewScanner(os.Stdin)
	scanner.Buffer(make([]byte, 4096), 1024*1024)
	for scanner.Scan() {
		var fixture struct {
			Kind string   `bson:"kind"`
			Doc  bson.Raw `bson:"doc"`
		}
		if err := bson.UnmarshalExtJSON(scanner.Bytes(), false, &fixture); err != nil {
			return err
		}
		construct, ok := constructors[fixture.Kind]
		if !ok {
			return fmt.Errorf("unknown kind %q", fixture.Kind)
		}
		target := construct()
		if err := bson.Unmarshal(fixture.Doc, target); err != nil {
			return fmt.Errorf("%s: %w", fixture.Kind, err)
		}
		if err := json.NewEncoder(os.Stdout).Encode(target); err != nil {
			return err
		}
	}
	return scanner.Err()
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
