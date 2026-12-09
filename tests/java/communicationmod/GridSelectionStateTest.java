package communicationmod;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;

public final class GridSelectionStateTest {
    private static int checks;

    private static void check(List<Object> actual, Object... expected) {
        if (actual.size() != expected.length) {
            throw new AssertionError("Wrong selection size: " + actual.size());
        }
        for (int i = 0; i < expected.length; i++) {
            if (actual.get(i) != expected[i]) {
                throw new AssertionError("Wrong card instance at " + i);
            }
        }
        checks++;
    }

    public static void main(String[] args) {
        Object target = new String("Strike");
        Object sameName = new String("Strike");
        Object other = new Object();
        List<Object> candidates = Arrays.asList(other, target);
        List<Object> empty = new ArrayList<>();

        check(GridSelectionState.selectedCards(empty, candidates, target, 1, true), target);
        check(GridSelectionState.selectedCards(empty, candidates, target, 1, false));
        check(GridSelectionState.selectedCards(empty, candidates, target, 0, true));
        check(GridSelectionState.selectedCards(empty, candidates, target, 2, true));
        check(GridSelectionState.selectedCards(empty, candidates, null, 1, true));
        check(GridSelectionState.selectedCards(empty, candidates, sameName, 1, true));
        check(GridSelectionState.selectedCards(empty, Collections.emptyList(), target, 1, true));
        check(GridSelectionState.selectedCards(Arrays.asList(other), candidates, target, 1, true), other);
        check(GridSelectionState.selectedCards(Arrays.asList(other, target), candidates, target, 2, true), other, target);
        check(GridSelectionState.selectedCards(empty, Arrays.asList(target, target), target, 1, true), target);
        check(empty);
        check(candidates, other, target);
        List<Object> selected = new ArrayList<>(Arrays.asList(target));
        List<Object> result = GridSelectionState.selectedCards(selected, candidates, other, 1, true);
        result.clear();
        check(selected, target);
        System.out.println("GRID_SELECTION_TESTS=PASS CHECKS=" + checks);
    }
}
