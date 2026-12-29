# Home traffic routing

With a tunnel, a video you watch on the couch leaves your house and comes back in. This sends it straight from the server to your phone. It's faster, uses less of your internet, and keeps that video off Cloudflare.

Your address and the links you send stay the same. If you only ever open slayarr at its home address, you don't need this.

## Turn it on

1. In your router, give the server a **fixed address** (often called a DHCP reservation).
2. Open **Settings › Your server › Home traffic routing**, check the address, and press **Set it up**. It takes up to a minute.

Port 8443 has to be open too. The install guide's file already has it. If yours is older, use `ports: ["8080:8080", "8443:8443"]`. With `network_mode: host`, there's nothing to do.

That's it. At home, video comes from the server. When you're out, it comes the usual way.

**What becomes public:** your server gets a name, like `quiet-otter.lancert.dev`, and anyone can look up that it points to `192.168.1.50`. They can't reach it from outside your home.

## If it can't be reached

Everything still plays the way it did before. Check these:

- **Your browser asked to reach devices on your network.** Allow it.
- **Port 8443** is open, in Docker and in the server's firewall.
- **The server's address changed.** Type the new one and press **Use this address**.
- **Your router hides it.** slayarr usually spots this. See below.

### If your router hides it

Some routers block public names that point inside your house ("DNS rebinding protection"). Leave that on, and make an exception for `lancert.dev`:

- **OpenWrt:** **Network › DHCP and DNS › Filter** (**General Settings** on older versions). Add `lancert.dev` to **Domain whitelist**, then **Save & Apply**. Or over SSH:

  ```bash
  uci add_list dhcp.@dnsmasq[0].rebind_domain='lancert.dev' && uci commit dhcp && /etc/init.d/dnsmasq restart
  ```

- **Other routers:** look for "DNS rebind" under DNS or security.
- **No such setting?** Use another DNS service, like `1.1.1.1`, on your device.

Then turn your device's Wi-Fi off and on, and press **Try it again**.

## How it works

Browsers only play video from an `https` address, and a home address can't have a certificate. [lancert.dev](https://lancert.dev), a free, open source service by Luca Corbo, gives yours a name that can. The certificate comes from [Let's Encrypt](https://letsencrypt.org) and its key stays on your server. **Your video never passes through lancert.dev.**

Links you send to friends and downloads still go the public way. [Casting from the server](casting.md) never needed this.

**Have your own certificate at home?** Send that address to slayarr's port 8080, keep the `Host` header, and set it instead:

```yaml
      HOME_URL: "https://tv.home.example.com"
```
