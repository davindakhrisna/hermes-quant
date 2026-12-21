INSERT INTO news_calendar_coverage (source, covered_from, covered_to)
VALUES ('combined_historical_extension', '2007-01-01T00:00:00+00:00', '2028-01-01T00:00:00+00:00')
ON CONFLICT DO NOTHING;
