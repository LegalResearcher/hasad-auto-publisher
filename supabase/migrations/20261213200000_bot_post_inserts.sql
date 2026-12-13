-- Immutable log of when the auto-publisher inserted each post, used for the
-- daily per-section publishing cap. Unlike posts.content_updated_at, editor
-- edits never touch it, and unlike posts.created_at (the source's pubDate) it
-- reflects the real insertion time.
CREATE TABLE IF NOT EXISTS public.bot_post_inserts (
    post_id     uuid PRIMARY KEY REFERENCES public.posts(id) ON DELETE CASCADE,
    category_id uuid NOT NULL,
    inserted_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS bot_post_inserts_cat_time_idx
    ON public.bot_post_inserts (category_id, inserted_at DESC);

ALTER TABLE public.bot_post_inserts ENABLE ROW LEVEL SECURITY;
GRANT ALL ON TABLE public.bot_post_inserts TO service_role;

-- Records every post the bot publishes (source_type 'حصاد اليوم - خاص').
-- Manual posts use a different default source_type, and urgent Telegram posts
-- use 'حصاد اليوم | أخبار عاجلة', so neither is counted.
CREATE OR REPLACE FUNCTION public.log_bot_post_insert()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'public'
AS $$
BEGIN
  IF NEW.category_id IS NOT NULL THEN
    INSERT INTO public.bot_post_inserts (post_id, category_id)
    VALUES (NEW.id, NEW.category_id)
    ON CONFLICT (post_id) DO NOTHING;
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_log_bot_post_insert ON public.posts;
CREATE TRIGGER trg_log_bot_post_insert
AFTER INSERT ON public.posts
FOR EACH ROW
WHEN (NEW.source_type = 'حصاد اليوم - خاص')
EXECUTE FUNCTION public.log_bot_post_insert();

-- One-time backfill for the last 2 days from the bot's own titles log, so the
-- cap is accurate on the day of rollout (best effort: matches title + source date).
INSERT INTO public.bot_post_inserts (post_id, category_id, inserted_at)
SELECT DISTINCT ON (p.id) p.id, p.category_id, l.created_at
FROM public.posts p
JOIN public.bot_published_titles_log l
  ON l.title = p.title AND l.pub_date = p.created_at
WHERE p.source_type = 'حصاد اليوم - خاص'
  AND p.category_id IS NOT NULL
  AND l.created_at >= now() - interval '2 days'
ORDER BY p.id, l.created_at
ON CONFLICT (post_id) DO NOTHING;
