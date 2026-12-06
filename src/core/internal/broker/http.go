package broker

import (
	"context"
	"fmt"
	"strconv"

	"hermes-quant/core/internal/market"
)

// HTTP adapts the MT5 bridge to the Broker seam. A retcode other than DONE is
// a failed order and never reported as a fill.
type HTTP struct {
	client *market.Client
}

func NewHTTP(client *market.Client) *HTTP { return &HTTP{client: client} }

func (h *HTTP) Place(ctx context.Context, order Order) (Fill, error) {
	res, err := h.client.Place(ctx, market.OrderRequest{
		Symbol:  order.Symbol,
		Side:    order.Side,
		Volume:  order.Volume,
		SL:      order.SL,
		TP:      order.TP,
		Comment: "hermes-quant",
	})
	if err != nil {
		return Fill{}, err
	}
	if res.Retcode != 10009 && res.Retcode != 10010 {
		return Fill{}, fmt.Errorf("broker: order rejected, retcode %d", res.Retcode)
	}
	if res.Ticket <= 0 || res.Price <= 0 {
		return Fill{}, fmt.Errorf("broker: invalid fill ticket=%d price=%v", res.Ticket, res.Price)
	}
	return Fill{Ticket: strconv.FormatInt(res.Ticket, 10), Price: res.Price}, nil
}
