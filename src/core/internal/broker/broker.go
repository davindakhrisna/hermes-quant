package broker

import (
	"context"
	"fmt"
	"sync/atomic"
)

// Order is what the gateway asks the execution engine to place. Prices are not
// passed by the caller in live mode; the adapter owns quote selection.
type Order struct {
	Symbol string
	Side   string
	Volume float64
	SL     float64
	TP     float64
}

// Fill is the execution receipt. Ticket is the broker identifier.
type Fill struct {
	Ticket string
	Price  float64
}

// Broker is the only seam between the control plane and MT5. Implementations
// must be idempotency-safe: the gateway never sends the same intent twice.
type Broker interface {
	Place(ctx context.Context, order Order) (Fill, error)
}

// Fake is a deterministic in-process broker used by tests and by the local
// paper profile. It never touches the network.
type Fake struct {
	Price float64
	seq   atomic.Int64
}

func NewFake(price float64) *Fake {
	if price <= 0 {
		price = 100
	}
	return &Fake{Price: price}
}

func (f *Fake) Place(_ context.Context, order Order) (Fill, error) {
	if order.Symbol == "" {
		return Fill{}, fmt.Errorf("broker: empty symbol")
	}
	if order.Volume <= 0 {
		return Fill{}, fmt.Errorf("broker: volume must be > 0")
	}
	n := f.seq.Add(1)
	return Fill{Ticket: fmt.Sprintf("FAKE-%d", n), Price: f.Price}, nil
}
