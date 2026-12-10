# Course Archiver: save your ALU courses before your accounts close

Course Archiver is a small desktop app that saves your **Canvas**, **Coursera** and **Perusall** courses into one
folder of web pages. You can open it in any browser, offline, for as long as you like.

The archive is organised like the platforms themselves, with a few extras they don't have:

- **One home page** for every course on every platform, grouped by term.
- **The same sidebar on every course page** (Home, Announcements, Syllabus, Modules, Assignments, Discussions,
  Grades, Pages, Files), plus **Previous / Next** links that follow the module order.
- **Search across everything you saved**: pages, assignments, discussions, readings and video transcripts.
- **A timeline** of every assignment and Perusall reading across all courses, with your scores and status
  (graded, late, missing).
- **Coursera videos with an interactive transcript.** Click any sentence to jump to that moment in the video, and
  captions show under it.

---

## Start the app

1. **Install Python (one time).**
   - **Windows:** go to https://www.python.org/downloads/, install it, and tick **"Add Python to PATH"**.
   - **Mac:** install it from the same page.
2. **Open the app.**
   - **Windows:** double-click **`Start on Windows.bat`**.
   - **Mac:** double-click **`Start on Mac.command`**. If macOS blocks it, right-click it, choose **Open**, then
     **Open** again.

The window has one tab per platform. Do them in order: **Canvas first** (it also finds your Perusall readings), then
Coursera, then Perusall. Everything is saved into **Documents\Course Archive**. Use **Change…** to pick another
folder, such as a USB drive. Click **Open my archive** at any time to see the result.

Running it again is safe: files you already saved are skipped, so you can stop (the **Stop** button) and continue
later.

---

## 1. Canvas tab

**What gets saved:** syllabus, front page, all pages and modules, assignment instructions, **your submissions,
grades, rubric scores and instructor feedback**, discussions (full threads), announcements, course files, quiz
descriptions, videos (see [Videos](#videos)), your personal Canvas files and your Canvas Inbox.

1. **Canvas address:** copy it from your browser's address bar, for example `https://xxxx.instructure.com`.
2. **Access token:** click **How do I get one?** in the app, or:
   Canvas → **Account** → **Settings** → **Approved Integrations** → **+ New Access Token**. Purpose:
   `Archive my courses`. Set the expiry a few days ahead. Click **Generate Token**, then copy the token.
3. Click **Connect and list my courses**, untick any courses you don't want, then click **Save selected courses**.

Treat the token like a password. The app never saves it. When you're done, delete it in Canvas
(Account → Settings → Approved Integrations).

> No **+ New Access Token** button? ALU has switched it off for students. Use Canvas's own exports instead
> (below).

**Canvas's own exports (worth doing too, 2 minutes):** in Canvas → **Account → Settings**, on the right side:
- **Download Submissions** → *Create Export*: a zip of every file you ever submitted.
- **Download Course Content** → *Generate ePub* for each course where the instructor turned it on.

---

## 2. Coursera tab

**What gets saved:** every module, with videos (if you choose a quality), transcripts in your language, slides,
readings with their images and files, and peer-graded assignment instructions. Quizzes, graded work and
discussions stay on Coursera, and each one gets a link to it.

1. **Sign in.** Coursera has no tokens, so the app reuses your Coursera sign-in. If you reach Coursera through
   Canvas (ALU single sign-on), the easy way is:
   - Click **Sign in with the capture browser**. A separate browser window opens.
   - In that window, sign in to Canvas and open one of your Coursera courses from its Canvas link.
   - Click **Sign in with the capture browser** again. The app picks up your sign-in by itself.

   By hand instead: open coursera.org in Chrome or Edge, press **F12**, open **Application → Cookies →
   https://www.coursera.org**, and copy the **Value** of the **CAUTH** row into the app.
2. Click **Connect and list my courses**. You can also paste a course link (for example
   `https://www.coursera.org/learn/learning-how-to-learn`) and click **Add**.
3. **Videos:** choose *Don't download videos* (fastest) or a quality. 360p is about 5–15 MB per lecture. Videos
   are saved with their subtitles, so they also play in VLC.
4. Click **Save selected courses**.

The cookie works like a password: the app only sends it to coursera.org and never saves it. Signing out of
Coursera in your browser ends it. Coursera allows downloads for your own personal use only.

**Also do this before ALU access ends:**
- **Keep your Coursera account.** In Coursera **Settings → Account**, if it uses your ALU email or ALU single
  sign-on, add or switch to a **personal email** and set a password.
- **Save your certificates.** **Profile → Accomplishments**: download each certificate PDF and copy its share
  link (you can add it to LinkedIn).

---

## 3. Perusall tab

Perusall has no student export, so the app **records what you see** and turns it into a PDF:

1. Click **Open capture browser**. A separate Edge or Chrome window opens. Sign in to Canvas there.
2. Open a Perusall reading through its Canvas link, and set up the view you want to keep (for example, with the
   comments panel open).
3. In the app, select the reading (or its course) and click **Capture page to PDF…**. Pick the page, keep
   **Long screenshot**, and click **Capture**. The app scrolls through the reading and saves it as **one long
   PDF page**, exactly as it looks in Perusall: the header and instructions panel at the top, then the whole
   document as one continuous strip with your highlights and comments. Don't scroll the browser while it works.
4. **Readings in several parts** ("Part 1 of 3"): the app goes through every part by itself. Each document part
   becomes its own long PDF, and YouTube or Vimeo videos are kept as links (with title and thumbnail) that play on
   the reading's page in your archive. The parts are listed in the same order as in Perusall. Capturing a
   reading again replaces the PDFs from its previous capture.
5. For ordinary pages such as **My scores**, choose **Print to PDF** instead (the text stays selectable).

Publisher readings are licensed: keep the PDFs for your own study and don't share them. The capture browser uses
its own profile, so your everyday browser isn't touched. **Forget browser sign-ins** signs it out of everything.

The tab also keeps the reading list and your own notes:

1. Click **Find readings in my Canvas archive**. This lists every Perusall reading linked from your Canvas
   courses, with its due date and a Google Scholar link to find the article again later. (This runs by itself
   after each Canvas save.)
2. **Your notes:** select a reading and click **Paste my notes…** to paste your comments as text (this makes them
   searchable), or **Attach files…** for PDFs and screenshots you saved yourself.
3. **Uploaded articles:** if an instructor uploaded a PDF and Perusall offers a download, download it and
   attach it to the reading.
4. Perusall course not linked from Canvas? Click **Add a course…** and **Add a reading…** to add it by hand.

---

## Videos

Every course has a **Videos** page that lists each video found in it, and every video also plays right where it
appears in the course:

- **Videos uploaded to Canvas** (recordings, media comments, video files) and **Coursera lectures** are downloaded
  and play offline in the built-in player, with captions and a clickable transcript when the course has them.
  Canvas videos are saved at up to 720p.
- **YouTube, Vimeo, Loom, Google Drive** and similar videos stay on their sites, so they need the internet. They
  become a card with the title and a saved thumbnail, and play inside the page when clicked. Each card also links
  to the original.

**YouTube only plays inside the archive when it is opened with *View archive*:** double-click
**View archive (Windows).bat** (or **View archive (Mac).command**) in the archive folder, or click **Open my
archive** in the app. This serves the archive from your own computer only; keep its window open while you browse.
Opening `index.html` directly also works, except that YouTube videos then show a link instead of playing.

---

## What's in the archive folder

```
Course Archive/
  View archive (Windows).bat / View archive (Mac).command  ← open your archive (videos play best this way)
  index.html          the start page: all your courses
  timeline.html       every deadline, with scores
  search.html         search everything
  log.html            parts that couldn't be saved (usually hidden by the instructor)
  Canvas/<course>/    one folder per course (pages, assignments, discussions, files…)
  Coursera/<course>/  one folder per module, with videos, transcripts and slides in "media"
  Perusall/<course>/  reading list, your notes and attached files
```

Each course also has a `_raw_data` folder with the original data in JSON, in case you ever want to rebuild it.

## For advanced users: text version

`canvas_archiver.py` does the same without a window:

```
python canvas_archiver.py                     # Canvas (asks for address and token)
python canvas_archiver.py --coursera          # Coursera (asks for the CAUTH cookie)
python canvas_archiver.py --help              # all options
```

Options include `--out D:\Backup`, `--skip-files`, `--max-file-mb 200`, `--video 360p` and `--lang fr`.
