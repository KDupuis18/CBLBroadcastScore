class FeedError(Exception):
    pass
def list_games(season): raise FeedError('Live CBL stats are not connected yet')
def fetch_box_score(g): raise FeedError('Live CBL stats are not connected yet')
