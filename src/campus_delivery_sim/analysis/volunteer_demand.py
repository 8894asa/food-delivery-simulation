"""Sales bands shape arrivals without determining projected counts."""

from random import Random

from ..models.order import DeliveryRequest


def weights(settings, column, *, delivery=False, alternative=False):
    demand = settings.demand
    levels = {0: demand["level_zero"], "Peak": demand["level_peak"]}
    slots = settings.service["ordering_end"] // 30
    profile = [levels.get(row[column], row[column]) for row in demand["sales_levels"][:slots]]
    if len(profile) != slots:
        raise ValueError("売上資料を使う受付終了は18:00以前に設定してください")
    if delivery and alternative:
        profile = [w * x for w, x in zip(profile, demand["alternative_weights"][:slots], strict=True)]
    lunch = slice(settings.service["lunch_start"] // 30, settings.service["lunch_end"] // 30)
    normalizer = sum(profile[lunch])
    return [w / normalizer for w in profile]


def arrivals(settings, condition, seed):
    profile = Random(f"{seed}:sales-day").randrange(len(settings.demand["dates"]))
    regular = weights(settings, profile)
    delivery = weights(settings, profile, delivery=True, alternative=condition.alternative_profile)
    ordinary_rng = Random(f"{seed}:ordinary")
    delivery_rng = Random(f"{seed}:delivery")
    destination_weights = settings.demand["destination_weights"]
    lunch_start, lunch_end = settings.service["lunch_start"], settings.service["lunch_end"]
    lunch_delivery = condition.delivery_lunch
    if condition.fee == 200 and not condition.fixed_demand:
        lunch_delivery *= settings.demand["fee_200_multiplier"]
    coverage = sum(destination_weights[d] for d in condition.destinations) / sum(destination_weights.values())
    ordinary, requests = [], []
    for slot, (w_regular, w_delivery) in enumerate(zip(regular, delivery)):
        start = slot * 30
        normal_rate = w_regular * condition.ordinary_lunch
        delivery_rate = w_delivery * lunch_delivery
        if condition.lunch_only and not lunch_start <= start < lunch_end:
            delivery_rate = 0
        migration = min(1, delivery_rate * coverage / normal_rate) if normal_rate and condition.migration else 0
        if normal_rate:
            at = start + ordinary_rng.expovariate(normal_rate / 30)
            while at < start + 30:
                ordinary.append((at, ordinary_rng.gauss(0, 1), ordinary_rng.random() < migration))
                at += ordinary_rng.expovariate(normal_rate / 30)
        if delivery_rate:
            # Reset by slot to limit the propagation of price/volume changes into other slots.
            delivery_rng.seed(f"{seed}:delivery:{slot}")
            at = start + delivery_rng.expovariate(delivery_rate / 30)
            index = 0
            while at < start + 30:
                destination = delivery_rng.choices(tuple(destination_weights), tuple(destination_weights.values()))[0]
                draw = delivery_rng.gauss(0, 1)
                if destination in condition.destinations:
                    requests.append((DeliveryRequest(f"{slot}-{index}", at, destination), draw))
                index += 1
                at += delivery_rng.expovariate(delivery_rate / 30)
    return ordinary, requests, settings.demand["dates"][profile]
