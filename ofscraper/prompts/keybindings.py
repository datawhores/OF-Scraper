fuzzy = {
    "toggle": [
        {"key": ["pagedown"]},
        {"key": ["home"]},
        {"key": ["end"]},
        {"key": ["pageup"]},
        {"key": ["s-right"]},
    ],
    "toggle-all": [{"key": ["c-a"]}],
    "toggle-all-false": [{"key": ["c-d"]}],
    "toggle-all-true": [{"key": ["c-s"]}],
}

select = {
    "answer": [
        {"key": ["s-right"]},
        {"key": ["pagedown"]},
        {"key": ["home"]},
        {"key": ["end"]},
        {"key": ["space"]},
        {"key": ["enter"]},
        {"key": ["pageup", "enter"]},
    ]
}

# Text and path prompts keep InquirerPy's default keys: only Enter answers.
# With the select keys, space answered too, so typing a User-Agent (or a
# path with a space) stopped at the first space and the rest of the typing
# went on into the next prompts. Home and End move the cursor again.
input = {}
file = {}
number = select
multiline = {
    "answer": [
        {"key": ["pagedown", "enter"]},
        {"key": ["home", "enter"]},
        {"key": ["end", "enter"]},
        {"key": ["pageup", "enter"]},
        {"key": ["space", "enter"]},
    ]
}
