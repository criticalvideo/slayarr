# Railguns: TVs in another house

**Not available yet.** We're still testing. There's no board to buy and nothing to download.

A railgun is a small board you plug in at someone else's house. It finds their TVs, and those join your list. You tap their TV, and what you picked starts playing. They don't touch a thing.

![ESP32-S3 railgun board powered over USB-C](https://slayarr.com/media/railgun.jpg)

## What you'll need

- A slayarr server they can reach over `https` ([how](tunnel.md))
- An ESP32-S3 board with the railgun software, and a USB charger

## Set one up

1. On your server, open **Settings › Your server › Railguns › Add a railgun**.
2. Name the house, like `Mom's`, tap **Make its link**, and copy the link.
3. Plug the board in at that house. Within a minute it has its own Wi-Fi, named `railgun-` and four characters.
4. Join that Wi-Fi on your phone. On the page that opens, pick the house's Wi-Fi, type its password and paste the link.

Its TVs show up as `Living Room TV (Mom's)`.

In **Settings › Your server › Railguns** you can rename it, restart it, change its Wi-Fi or remove it. Removing it ends its key. It updates itself.

## A server somewhere else, TVs at home

With a railgun at home, the server doesn't have to be there. It can run on a rented machine.

- **Use [your own domain](tunnel.md#your-own-domain), not a tunnel.** The machine already has a public address.
- **Test your provider from it first.** Some block hosting companies.
- **Check its traffic limit.** An hour at 8 Mbps is about 3.6 GB in and 3.6 GB out.
- **It asks for a setup code** the first time. That's [in its log](../INSTALL.md#first-time-you-open-it).
