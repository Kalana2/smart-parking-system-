# Lessons

- Run Python tests per service; one combined run collides on module names (`config`, `publisher`).
- Calibrating a camera with 4 points always fits exactly, so a wrong click goes unseen: ask for 6 or more.
- A slot must be freed only by the camera that occupied it; a silent camera is not evidence a car left.
- `git add <dir>` swept an unfinished file into a commit once: name the files.
- Test the real page in a browser (headless Chrome over the DevTools protocol); unit tests missed that
  the old calibration page could never draw.
- The user's dev RabbitMQ holds port 5672: smoke-test on a private network, never stop their containers.
