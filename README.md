<p align="center">
  <img src="app/static/logo.svg" alt="" width="110">
</p>
<h1 align="center">PrintBridge</h1>
<p align="center">Add the right printer to any computer by typing a six-character code.</p>

PrintBridge is a free, open source print manager that you run on your own
network. You list your printers once, and each one gets a short **quick code**.
Anyone who needs a printer types its code, and PrintBridge sets the printer up on
their computer. They don't have to look up network addresses or hunt for drivers.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/console-printers-dark.png">
  <img src="docs/images/console-printers-light.png" alt="The Printers page: four printers, each with its location, address, driver and quick code">
</picture>

> **PrintBridge is still young.** It works, but it isn't ready for an office that
> depends on it every day. Try it on a network you trust, and read
> [what to know before you start](#what-to-know-before-you-start).

## What you can do with it

- **Add printers quickly.** A code never runs out, so one code can set up a whole team.
- **Label your printers.** Print a label for each printer with its name and code, and people can help themselves.
- **Manage everything in one place.** Printers, drivers, computers and people are all in a web page.
- **Install the maker's driver on Windows.** Upload it once, and each computer gets it with the printer.
- **Stay in control.** Admins can change things, and other people can only look. You can replace a code or cut off a computer at any time.
- **See what gets printed.** Computers with the Windows app report their print jobs to the dashboard. On Linux and Mac it takes [one extra step](agent/README.md#usage).

## How it works

1. **The server** runs on one computer and holds your list of printers.
2. **The app** goes on each computer that needs a printer. People sign in and type a code.
3. **Printing goes straight to the printer**, not through the server.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/desktop-app-dark.png">
  <img src="docs/images/desktop-app-light.png" alt="The Windows app: typing a quick code, and the list of printers on this computer" width="640">
</picture>

## Will it work for me?

| | Server | Adding printers |
|---|---|---|
| **Windows** | Yes | Yes, with an app |
| **Linux** | Yes | Yes, with a command |
| **Mac** | Yes, [from the source code](docs/SERVER.md#from-the-source-code) | Yes, with a command, [from the source code](agent/README.md) |

Your printers need to be on the network. Most made since about 2015 work without
a special driver. Older ones may need the maker's driver, which PrintBridge can
install [on Windows only](docs/VENDOR_DRIVERS.md) for now.

## Try it

1. **Start the server.** Get the server file for your computer from the
   [downloads page](https://github.com/Evalote/PrintBridge/releases/latest) and open it.
   ([Which file do I need?](docs/DOWNLOADS.md)) Then go to
   `http://127.0.0.1:8000/` in your browser.
2. **Create your account.** A new server opens with a setup guide that leads you
   through this and the next two steps. A username and a password are enough. Do
   it right away: until the first account exists, anyone on your network can open
   and change everything.
3. **Add your printers.** Press **Find printers** to search your network, and
   select the ones to add. Or type a printer's address yourself, such as
   `192.168.1.50`. Each printer gets its own quick code.
   ([Printer not found?](docs/SERVER.md#finding-printers-on-the-network))
4. **Set it up on a computer.** Install the Windows app from the same downloads
   page. It asks for your server's address, such as `192.168.1.10:8000`, and for
   your account. Press **Add a printer** and type the code. Windows then asks
   for an administrator's permission.
   On Linux, [use the command instead](docs/DOWNLOADS.md).

Windows may warn that it "protected your PC", because the programs aren't signed
with a paid certificate yet. Choose **More info**, then **Run anyway**.

To keep the server running all the time, [use Docker](docs/SERVER.md#docker).

## What to know before you start

- **Keep it on a network you trust.** Don't put it on the internet. For
  anything beyond a test, [turn on HTTPS](docs/HTTPS.md) on the System settings
  page, so that passwords are encrypted.
- **Treat quick codes like a door code.** Anyone who has one and can reach the
  server can add that printer, until you replace the code. You can also set an
  end date or a maximum number of computers for a code.
- **Print jobs are reported from Windows computers with the app, even while it is closed.** Only for printers added with PrintBridge. [What is sent](agent/README.md#print-jobs-on-windows)

## Help and more

- <a id="if-no-admin-can-sign-in"></a>**Locked out?** [Give an admin a new password](docs/SERVER.md#if-no-admin-can-sign-in)
- **Server settings, accounts and security:** [Running the server](docs/SERVER.md)
- **Printer drivers:** [Vendor drivers](docs/VENDOR_DRIVERS.md)
- **Mac, Linux and scripts:** [The command line client](agent/README.md)
- **Something not working?** [Open an issue](https://github.com/Evalote/PrintBridge/issues)
- **Want to help?** [Contributing](CONTRIBUTING.md) and [what's planned](docs/ROADMAP.md)

## License

Copyright 2026 the PrintBridge authors. Free to use under the
[Apache License 2.0](LICENSE).
