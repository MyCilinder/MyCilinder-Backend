package counters

import (
	"context"
	"errors"
	"strconv"
	"time"

	"github.com/redis/go-redis/v9"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

// Redis keys (Data Design §3.2). ElastiCache runs with cluster mode disabled, so the
// multi-key scripts below are safe.
func statsKey(id string) string { return "stats:" + id }
func deltaKey(id string) string { return "stats:delta:" + id }

const dirtyKey = "stats:dirty"

// fields is the order every script returns counters in.
var fields = []string{string(domain.Views), string(domain.Likes), string(domain.Comments)}

// Redis is the Backend on go-redis.
type Redis struct{ rdb redis.Cmdable }

// NewRedis returns a Backend on rdb.
func NewRedis(rdb redis.Cmdable) *Redis { return &Redis{rdb: rdb} }

// Get reads stats:{id}. hit is false when the key does not exist.
func (r *Redis) Get(ctx context.Context, id string) (domain.Stats, bool, error) {
	vals, err := r.rdb.HMGet(ctx, statsKey(id), fields...).Result()
	if err != nil {
		return domain.Stats{}, false, err
	}
	hit := false
	for _, v := range vals {
		if v != nil {
			hit = true
		}
	}
	if !hit {
		return domain.Stats{}, false, nil
	}
	s, err := parseStats(vals)
	return s, err == nil, err
}

// rebuildScript populates stats:{id} from the durable counters (ARGV 1-3) plus the
// pending delta, unless another request populated it first, and returns the counters.
var rebuildScript = redis.NewScript(`
if redis.call('EXISTS', KEYS[1]) == 1 then
  return redis.call('HMGET', KEYS[1], 'views', 'likes', 'comments')
end
local d = redis.call('HMGET', KEYS[2], 'views', 'likes', 'comments')
local out = {}
for i = 1, 3 do
  out[i] = string.format('%d', tonumber(ARGV[i]) + (tonumber(d[i]) or 0))
end
redis.call('HSET', KEYS[1], 'views', out[1], 'likes', out[2], 'comments', out[3])
redis.call('EXPIRE', KEYS[1], ARGV[4])
return out
`)

// Rebuild populates stats:{id} from base plus the pending delta with the given TTL and
// returns the result.
func (r *Redis) Rebuild(ctx context.Context, id string, base domain.Stats, ttl time.Duration) (domain.Stats, error) {
	res, err := rebuildScript.Run(ctx, r.rdb, []string{statsKey(id), deltaKey(id)},
		base.Views, base.Likes, base.Comments, int64(ttl/time.Second)).Slice()
	if err != nil {
		return domain.Stats{}, err
	}
	return parseStats(res)
}

func parseStats(vals []any) (domain.Stats, error) {
	if len(vals) != 3 {
		return domain.Stats{}, errors.New("counters: unexpected reply")
	}
	var n [3]int64
	for i, v := range vals {
		switch x := v.(type) {
		case nil:
		case string:
			p, err := strconv.ParseInt(x, 10, 64)
			if err != nil {
				return domain.Stats{}, errors.New("counters: bad counter value")
			}
			n[i] = p
		case int64:
			n[i] = x
		default:
			return domain.Stats{}, errors.New("counters: unexpected reply")
		}
	}
	return domain.Stats{Views: n[0], Likes: n[1], Comments: n[2]}, nil
}
