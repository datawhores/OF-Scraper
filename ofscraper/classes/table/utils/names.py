import re

col_names = (
    "Number",
    "Download_Cart",
    "UserName",
    "Downloaded",
    "Unlocked",
    "Download_Type",
    "other_posts_with_media",
    "Length",
    "Mediatype",
    "Post_Date",
    "Post_Media_Count",
    "Responsetype",
    "Price",
    "Post_ID",
    "Media_ID",
    "Text",
)

input_only_names = ("num_per_page", "page")

PINNED_COLUMNS = ("number", "download_cart")
EXTRA_COLUMNS = {"post_media_count", "responsetype", "price", "post_id", "media_id"}


def get_col_names(show_extra=True):
    for ele in col_names:
        if show_extra or ele.lower() not in EXTRA_COLUMNS:
            yield ele.lower()


def get_input_names():
    for ele in [*col_names, *input_only_names]:
        yield ele.lower()


post_col_names = (
    "Number",
    "Download_Cart",
    "UserName",
    "Unlocked",
    "Total_Cost",
    "Total_Media",
    "New_Media",
    "Photos",
    "New_Photos",
    "Videos",
    "New_Videos",
    "Audios",
    "New_Audios",
    "Video_Length",
    "New_Video_Length",
    "Audio_Length",
    "New_Audio_Length",
    "Cost_Per_Vid_Sec",
    "New_Cost_Per_Vid_Sec",
    "Cost_Per_Photo",
    "New_Cost_Per_Photo",
    "Cost_Per_Audio",
    "New_Cost_Per_Audio",
    "Cost_Per_Audio_Sec",
    "New_Cost_Per_Audio_Sec",
    "Cost_Per_Media",
    "New_Cost_Per_Media",
    "Shared_Bundles",
    "Responsetype",
    "Post_Date",
    "Post_ID",
    "Text",
)

POST_AUDIO_COLUMNS = {
    "audios",
    "new_audios",
    "audio_length",
    "new_audio_length",
    "cost_per_audio",
    "new_cost_per_audio",
    "cost_per_audio_sec",
    "new_cost_per_audio_sec",
}
POST_EXTRA_COLUMNS = POST_AUDIO_COLUMNS | {"post_date"}


def get_post_col_names(show_extra=True):
    for ele in post_col_names:
        if show_extra or ele.lower() not in POST_EXTRA_COLUMNS:
            yield ele.lower()


COLUMN_LABELS = {
    "download_cart": "Download Cart",
    "username": "Username",
    "download_type": "Download Type",
    "other_posts_with_media": "Other Posts",
    "mediatype": "Media Type",
    "post_date": "Post Date",
    "post_media_count": "Post Media",
    "responsetype": "Response",
    "post_id": "Post ID",
    "media_id": "Media ID",
    "video_length": "Video Len",
    "new_video_length": "New Vid Len",
    "audio_length": "Audio Len",
    "new_audio_length": "New Aud Len",
    "cost_per_vid_sec": "$/Vid Sec",
    "new_cost_per_vid_sec": "New $/Vid Sec",
    "cost_per_photo": "$/Photo",
    "new_cost_per_photo": "New $/Photo",
    "cost_per_audio": "$/Audio",
    "new_cost_per_audio": "New $/Audio",
    "cost_per_audio_sec": "$/Aud Sec",
    "new_cost_per_audio_sec": "New $/Aud Sec",
    "cost_per_media": "$/Media",
    "new_cost_per_media": "New $/Media",
    "shared_bundles": "Shared",
}


def column_label(key: str) -> str:
    """Human-readable label for a table column key."""
    return COLUMN_LABELS.get(key.lower(), re.sub("_", " ", key).title())
