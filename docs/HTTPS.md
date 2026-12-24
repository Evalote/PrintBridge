# HTTPS

HTTPS encrypts what computers and the server send each other. Without it,
someone on the same network could read passwords and quick codes.

It is off until an admin turns it on. You need no domain name and no other
software, and `http://` addresses keep working.

## Turn it on

1. Open the console, sign in as an admin and go to **System settings**.
2. Under **Secure connection (HTTPS)**, check the server's addresses. List every
   name and IP address that people type to open the console. Then press **Turn on HTTPS**.
3. [Install the certificate](#install-the-certificate) on the computers where people open the console in a browser.
4. Open the `https://` address that the page shows, and sign in there. The port is
   the same as before, so Docker and firewall settings don't change.
5. If that works, tick **Always use HTTPS in browsers**. Pages opened with `http://` then go
   to `https://` by themselves, and links in emails use it too.

Give the server a fixed IP address, or use a name. When its address changes, add the new
one in the same place. Computers don't have to install the certificate again.

## The app and the command line client

They need nothing. A version newer than 0.2.0 that connects to an `http://` address switches
to HTTPS as soon as the server offers it, and keeps this computer's key. Print job reports do too. Older versions keep
using `http://`, so update them to encrypt their connection.

If you type an address that starts with `https://` for the first time, they show the
certificate's fingerprint and ask whether to trust it. Compare it with **Certificate
fingerprint** in the console. In scripts, use `--trust-certificate <fingerprint>`.

## Install the certificate

Public certificates can't be made for an address like `192.168.1.10`, so the server makes its own.
Browsers warn about it until the computer trusts it. You can still go on past the warning, and
the connection is encrypted then too, but the browser can't tell whether it reached the right server.

Press **Download certificate** in the console, or open `http://<server's address>:8000/certificate.crt`. Then:

- **Windows:** open the file, then **Install Certificate** > **Local Machine** > **Place all
  certificates in the following store** > **Browse** > **Trusted Root Certification Authorities**.
  Or in PowerShell as Administrator, in the folder with the file:
  `Import-Certificate -FilePath printbridge.crt -CertStoreLocation Cert:\LocalMachine\Root`
- **Many Windows computers:** with Group Policy, under Computer Configuration > Policies >
  Windows Settings > Security Settings > Public Key Policies > Trusted Root Certification Authorities.
- **Mac:** open the file to add it to Keychain Access. Double-click it there, and under **Trust**
  choose **Always Trust**.
- **Ubuntu and Debian:** `sudo cp printbridge.crt /usr/local/share/ca-certificates/ && sudo update-ca-certificates`.
  Chrome and Firefox on Linux have their own list: import the file in the browser's certificate settings, under **Authorities**.
- **iPhone and iPad:** open the file, install the profile in Settings, then turn it on under General > About >
  Certificate Trust Settings.

Restart the browser afterwards.

## Your own certificate

With a domain name you can use a public certificate, for example from Let's Encrypt, or one from your
company. Browsers then show no warning and nothing has to be installed. Put the certificate, with its chain, and
the key in PEM files that the server can read, set these variables and restart the server:

| Variable | Purpose |
|---|---|
| `PRINTBRIDGE_HTTPS_CERTIFICATE` | Path of the certificate file |
| `PRINTBRIDGE_HTTPS_KEY` | Path of the key file. Leave it out if the key is in the certificate file |

A renewed file is loaded within an hour. The server doesn't request or renew public certificates itself.

A reverse proxy in front of the server works too, as before. Start the server with
`--forwarded-allow-ips <proxy address>`, or everyone appears to share the proxy's address.

## Good to know

- **Turning it off:** untick **Always use HTTPS in browsers**, and browsers can use either. The server goes on answering
  HTTPS, because apps that switched to it would lose the server otherwise.
- **If you can't get in:** open `http://127.0.0.1:8000/` on the server itself. That is never sent on to HTTPS.
- **The first switch** of an app from `http://` to HTTPS can't tell whether someone is tampering with the network at
  that moment. From then on, it accepts only that server's certificate. To rule this out, type the `https://` address and compare the
  fingerprint.
- **Files:** the certificates and their keys are in `https_ca.pem` and `https_server.pem` in the data folder. Keep copies of that
  folder private. Someone with `https_ca.pem` could pretend to be this server, but not other public websites: it is only
  valid for private addresses and the names you entered.
- **A new certificate** is needed if you add a public domain name later, or if someone copied `https_ca.pem`. The console
  asks in the first case. In the second, stop the server, delete both files, start it and turn HTTPS on
  again. Every computer then has to trust the new certificate.
- **It renews itself.** The certificate that computers trust is valid for ten years.
- **Started with `uvicorn app.main:app`?** HTTPS needs `python -m app.serve` instead.
- After the first update to a version with this, people who already used HTTPS through a reverse proxy sign in once more.
