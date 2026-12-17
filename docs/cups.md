# CUPS printing over IPP

Use this connection for an ESC/POS printer already shared as a **raw queue** on a CUPS server. Home Assistant renders the receipt and sends the bytes to the queue. No local CUPS client or USB passthrough to Home Assistant is required.

## Setup

1. Confirm that the queue accepts raw ESC/POS data and is reachable from Home Assistant. Restrict access to trusted clients. This adapter does not send login credentials.
2. In **Settings → Devices & services**, add **ESC/POS Thermal Printer** and select **CUPS (IPP / IPPS)**.
3. For a queue at `ipp://cups.local:631/printers/CatPrint_USB`, enter `cups.local` as the server, `631` as the port and `CatPrint_USB` as the queue. Use the actual host or add-on hostname reachable from Home Assistant Core. An ingress URL points to a web interface.
4. Enable TLS for IPPS with a certificate trusted by Home Assistant and a hostname matching the certificate. Plain IPP sends receipt contents unencrypted.
5. Choose the printer profile and paper width. Setup queries the queue without printing. Use **Sample test print** on the device page to check the logo, text, QR code and cut.

Use **Reconfigure** to move an entry to a different queue. Queue names can contain letters, digits, underscores, dots and hyphens. Enter the queue name alone, without the path.

## Status and troubleshooting

- **Online** indicates that CUPS accepts jobs on the queue. A paused queue can still accept jobs. **Last Print** records server acceptance. Check CUPS for physical completion, paper or cover problems.
- The adapter sends `application/vnd.cups-raw`. A filtering driver, PDF-only queue or printer that does not understand ESC/POS may reject the job or produce unreadable output.
- If setup fails, check queue sharing, IPP access, port and TLS. If a timeout occurs, check the CUPS job list before printing again. The adapter does not resubmit automatically.
