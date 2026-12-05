// Isolated world only: SDK must not emit raw diagnostics or message content.
for (const method of ['log','info','debug','warn','error']) console[method]=()=>{};
