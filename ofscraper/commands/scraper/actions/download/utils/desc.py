_ZERO_BYTES = (0, None, "", "0", "0 bytes", "0 B")


class _DownloadDesc(str):
    def format(self, *args, **kwargs):
        if args or not kwargs:
            return super().format(*args, **kwargs)
        p_count = kwargs.get("p_count", 0)
        v_count = kwargs.get("v_count", 0)
        a_count = kwargs.get("a_count", 0)
        forced_skipped = kwargs.get("forced_skipped", 0)
        skipped = kwargs.get("skipped", 0)
        stopped = kwargs.get("stopped", 0)
        sumcount = kwargs.get("sumcount", 0)
        mediacount = kwargs.get("mediacount", 0)
        dl_bytes = kwargs.get("total_bytes_download", 0)
        total_bytes = kwargs.get("total_bytes", 0)

        counts = []
        if p_count:
            counts.append(f"{p_count}p")
        if v_count:
            counts.append(f"{v_count}v")
        if a_count:
            counts.append(f"{a_count}a")
        if forced_skipped:
            counts.append(f"{forced_skipped} skip")
        if skipped:
            counts.append(f"{skipped} fail")
        if stopped:
            counts.append(f"{stopped} stop")

        parts = [f"DL {sumcount}/{mediacount}"]
        if counts:
            parts.append(" ".join(counts))
        if dl_bytes not in _ZERO_BYTES or total_bytes not in _ZERO_BYTES:
            parts.append(f"{dl_bytes}/{total_bytes}")
        return " | ".join(parts)


desc = _DownloadDesc(
    "DL {sumcount}/{mediacount} | {p_count}p {v_count}v {a_count}a | {total_bytes_download}/{total_bytes}"
)
