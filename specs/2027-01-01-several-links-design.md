# Several links in New Download

Asked 2026-12-26 ("6"), kind B "a list of links" 2026-12-27 ("6-B"), at
most 10 links for now and approach A picked 2027-01-01.

## Why

Links to download often arrive several at a time (a chat, a mail, a text
note). Today New Download takes one: pasting three links puts all three in
the box as ONE link with line breaks in it (checked in Qt), and that
download fails. Dropping such a text on the window already adds every link
in it, but with no window: no folder, queue or other choice.

## Goals

- New Download's link box takes up to **10** links, one per line or
  separated by spaces. The folder, category, queue, connections, "Start
  download immediately", and Advanced's Referer / User-Agent / quality
  apply to each of them.
- One link behaves exactly as today: name box, the server's name filled in
  (B7), yt-dlp ticked for a video site.
- The Paste button and the clipboard pre-fill bring in every link of the
  copied text.

## Non-goals

- More than 10 at once (later, if wanted).
- Opening a .txt file of links.
- A list with a tick box, name and size per link (approach B).
- Ctrl+V on the main window (approach C).
- Any change to dropping text on the window: it keeps adding every link,
  with no limit.

## Anti-goals

- A link quietly left out. More than 10 is refused in words, never cut to
  the first 10.
- A file link sent to yt-dlp because another link in the list is a video.

## Approaches

- **A, picked.** New Download takes several links; its settings apply to
  all. Uses the window the user knows; with 10 links the user can read the
  list, so per-link names and sizes add little.
- B. A separate window listing each link with a tick box, its name and
  size (asked from each server). Shows what each file is before adding; a
  new window and 10 server questions.
- C. Ctrl+V on the main window adds the copied links with the default
  settings, as a drop does. Least to build; no folder or queue choice.

## Behaviour

- The link box grows with its lines (one line tall for one link, a few
  lines at most, then it scrolls). Enter starts a new line.
- "Links" are what a text drop takes today: the words of the text, without
  the brackets, quotes or full stop around them, that are http(s) or
  magnet links (or a .torrent file on this PC). One shared helper serves
  the drop and the dialog.
- **Two or more links:** a line under the box says "3 links". The name box
  is greyed out ("Named from each link"), and no name is asked from a
  server. Each link is named as it would be with nothing typed.
- **More than 10:** the line says "Only 10 links at a time - 13 pasted"
  and Download is off until there are 10 or fewer.
- **Only one link, or text with no link in it:** as today (the box's text
  is the download's link).
- **yt-dlp with several links:** each link goes to yt-dlp only if it is a
  video-site link (`yt_dl.is_ytdlp_url`), as when added with the dialog off;
  the chosen quality applies to those. The "Use yt-dlp" tick is greyed out.
- Torrent links (magnets, .torrent links) in the list are added as torrents,
  as one typed in the link box is today.
- Adding: each link goes the way a link added with the dialog off goes
  (`ask=False`), with this dialog's answers. A link already in the list is
  not added and says "Already in the list", as today. One toast then says
  "Added 7 downloads".
- "Don't show this again" works as today.

## Left to the builder

- The widget for the box (a QPlainTextEdit that looks like the line edit
  is the obvious one) and its exact heights.
- Where the shared link helper lives (`utils` keeps the dialog from
  importing the window).
- The counting line's look.
