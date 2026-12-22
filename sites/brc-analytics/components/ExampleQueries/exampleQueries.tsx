import {
  type DropdownMenuButtonKey,
  type DropdownMenuButtonProps,
} from "@databiosphere/findable-ui/lib/components/common/DropdownMenu/common/entities";
import { DropdownMenu } from "@databiosphere/findable-ui/lib/components/common/DropdownMenu/dropdownMenu";
import { CHIP_PROPS } from "@databiosphere/findable-ui/lib/contracts/mui/Chip/constants";
import { SVG_ICON_PROPS } from "@databiosphere/findable-ui/lib/styles/common/mui/svgIcon";
import ArrowDropDownRoundedIcon from "@mui/icons-material/ArrowDropDownRounded";
import { type JSX } from "react";
import { EXAMPLE_CATEGORIES, MENU_PROPS } from "./constants";
import {
  StyledChip,
  StyledExampleQueries,
  StyledMenuItem,
} from "./exampleQueries.styles";
import type { Props } from "./types";
import { getOnSelect } from "./utils";

/**
 * Example questions, as chips that each open a menu of questions on a topic.
 * Choosing a question closes its menu and sends it.
 * @param props - Component props.
 * @param props.className - Class name, for the caller to lay out the chips.
 * @param props.onSend - Sends the chosen question.
 * @returns The example question chips and their menus.
 */
export const ExampleQueries = ({ className, onSend }: Props): JSX.Element => {
  return (
    <StyledExampleQueries className={className}>
      {EXAMPLE_CATEGORIES.map(({ label, queries }) => (
        <DropdownMenu
          {...MENU_PROPS}
          button={(props): JSX.Element => renderButton(props, label)}
          key={label}
        >
          {({ closeMenu }): JSX.Element[] =>
            queries.map((query) => (
              <StyledMenuItem
                key={query}
                onClick={getOnSelect(query, onSend, closeMenu)}
              >
                {query}
              </StyledMenuItem>
            ))
          }
        </DropdownMenu>
      ))}
    </StyledExampleQueries>
  );
};

function renderButton(
  {
    open: _open,
    ...props
  }: Pick<DropdownMenuButtonProps, DropdownMenuButtonKey>,
  label: string
): JSX.Element {
  return (
    <StyledChip
      {...props}
      color={CHIP_PROPS.COLOR.SECONDARY}
      component="button"
      label={
        <>
          {label}
          <ArrowDropDownRoundedIcon
            color={SVG_ICON_PROPS.COLOR.INK_LIGHT}
            fontSize={SVG_ICON_PROPS.FONT_SIZE.SMALL}
          />
        </>
      }
      variant={CHIP_PROPS.VARIANT.OUTLINED}
    />
  );
}
