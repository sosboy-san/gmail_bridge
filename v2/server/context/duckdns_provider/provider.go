// Package duckdns registers the libdns DuckDNS provider with the GMB gateway.
package duckdns

import (
	"fmt"

	"github.com/caddyserver/caddy/v2"
	"github.com/libdns/duckdns"
)

func init() {
	caddy.RegisterModule(&Provider{})
}

// Provider retains the JSON configuration emitted by GMB's setup and maintenance.
type Provider struct {
	duckdns.Provider
}

func (*Provider) CaddyModule() caddy.ModuleInfo {
	return caddy.ModuleInfo{
		ID:  "dns.providers.duckdns",
		New: func() caddy.Module { return &Provider{} },
	}
}

func (p *Provider) Provision(_ caddy.Context) error {
	replacer := caddy.NewReplacer()
	for _, setting := range []*string{&p.APIToken, &p.OverrideDomain, &p.Resolver} {
		*setting = replacer.ReplaceAll(*setting, "")
	}
	if p.APIToken == "" {
		return fmt.Errorf("DuckDNS API token is required")
	}
	return nil
}

var _ caddy.Provisioner = (*Provider)(nil)
