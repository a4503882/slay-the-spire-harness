package communicationmod;

import java.util.ArrayList;
import java.util.List;

/** Public grid selection, including a single purge choice awaiting confirmation. */
final class GridSelectionState {
    private GridSelectionState() { }

    static <T> List<T> selectedCards(List<T> selected, List<T> candidates,
                                   T pendingCard, int numCards, boolean pendingPurge) {
        ArrayList<T> result = new ArrayList<>(selected);
        if (result.isEmpty() && pendingPurge && numCards == 1 && pendingCard != null) {
            for (T candidate : candidates) {
                // Use the actual candidate instance, never an equal card or a stale preview.
                if (candidate == pendingCard) {
                    result.add(pendingCard);
                    break;
                }
            }
        }
        return result;
    }
}
