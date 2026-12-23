package broker

import (
	"context"
	"errors"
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

// RejectionError is a definite pre-submit/broker rejection. Anything else
// returned by Place (transport error, timeout, 5xx/503) has an ambiguous
// outcome and must be treated as unknown.
type RejectionError struct {
	Reason string
}

func (e *RejectionError) Error() string { return e.Reason }

func IsRejection(err error) bool {
	var rej *RejectionError
	return errors.As(err, &rej)
}

// Broker is the only seam between the control plane and MT5. Implementations
// must be idempotency-safe: the gateway never sends the same intent twice.
type Broker interface {
	Place(ctx context.Context, order Order) (Fill, error)
}

// Closer is implemented by brokers that can flatten a confirmed fill. The
// gateway uses it when post-fill guardrails detect a race and must fail closed.
type Closer interface {
	Close(ctx context.Context, ticket string) (float64, error)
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
		return Fill{}, &RejectionError{Reason: "broker: empty symbol"}
	}
	if order.Volume <= 0 {
		return Fill{}, &RejectionError{Reason: "broker: volume must be > 0"}
	}
	n := f.seq.Add(1)
	return Fill{Ticket: fmt.Sprintf("FAKE-%d", n), Price: f.Price}, nil
}

func (f *Fake) Close(_ context.Context, ticket string) (float64, error) {
	if ticket == "" {
		return 0, &RejectionError{Reason: "broker: empty ticket"}
	}
	return f.Price, nil
}
