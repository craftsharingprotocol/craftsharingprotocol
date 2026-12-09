import os

HERE = os.path.dirname(os.path.abspath(__file__))
START = "// ---------------- H helper library"
END = "// ---------------- storyboard ----------------"
SOUND_BANNER = "\n// ---------------- SOUND kit (unchanged) ----------------\n"
WRAPPER = '<!doctype html><html><head><meta charset=utf8></head><body style="margin:0">{}</body></html>'


def read(name):
    with open(os.path.join(HERE, name)) as handle:
        return handle.read()


def write(name, text):
    with open(os.path.join(HERE, name), "w") as handle:
        handle.write(text)


storyboard = read("csp-storyboard-v2.html")
core = storyboard[storyboard.index(START) : storyboard.index(END)]
player = (
    read("player_head.html") + core + "\n" + read("score.js") + SOUND_BANNER + read("sound.js") + read("player_tail.js")
)
write("csp-explainer.html", player)
write("explainer-wrapped.html", WRAPPER.format(player))
print(len(player))
